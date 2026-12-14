import datetime
import unittest
from unittest.mock import Mock, patch

import requests

from railgo.parser import pipe
from railgo.parser.collection import collect_batch
from railgo.parser.models.train import TrainModel
from railgo.parser.parse import train


def service(code):
    item = TrainModel()
    item.code, item.number = code, "C1001"
    item.batch_date = datetime.date(2026, 12, 14)
    item._dataBeginDay = "20261226"
    item.listed_dates = {"20261226", "20261227"}
    return item


def response(data):
    return Mock(json=lambda: {"data": data})


def calendar(day, flag=1):
    return response({"running_list": [{"date": day, "flag": flag}]})


def collect(items):
    def submit(item, stage):
        return pipe.train(item, Mock(), planner=True, visits=train.StationVisits(), retry_stage=stage)

    return collect_batch(items, submit)


@patch.object(pipe, "EXPORTER")
@patch.object(train, "get")
@patch.object(train, "post")
class AuditTests(unittest.TestCase):
    def test_only_retry_missing_timetable(self, post, get, exporter):
        item = service("old")
        post.side_effect = [calendar("20261226"), response({})]
        row = dict(station_train_code="C1001", arrive_day_diff="0",
                   arrive_time="08:00", start_time="08:00", station_name="长春",
                   station_telecode="CCT", stopover_time="----")
        get.side_effect = [response({"data": []}), response({"data": [
            row, dict(row, station_name="延吉西", station_telecode="YXL", arrive_time="10:00",
                      start_time="----")]})]
        report = collect([item])
        self.assertEqual((report["retried"], report["recovered"], report["exported"]), (1, 1, 1))
        self.assertEqual(report["cases"]["old"]["first"]["reason"], "empty_timetable")
        self.assertIsNone(report["cases"]["old"]["final"])
        self.assertEqual((post.call_count, get.call_count), (2, 2))
        exporter.exportTrainInfo.assert_called_once_with(item)

    def test_conflicting_calendar_uses_another_listed_date_once(self, post, get, exporter):
        item = service("old")
        item.shared_number = True
        post.side_effect = [calendar("20261228"), calendar("20261228")]
        report = collect([item])
        self.assertEqual(report["reasons"], {"calendar_conflict": 1})
        self.assertEqual([c.kwargs["data"]["queryDate"] for c in post.call_args_list],
                         ["20261226", "20261227"])
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["cases"]["old"]["final"]["active_dates"], ["20261228"])
        get.assert_not_called()
        exporter.exportTrainInfo.assert_not_called()

    def test_missing_calendar_response_is_not_a_no_service_calendar(self, post, get, exporter):
        item = service("27000K332500")
        item.number = "K3325"
        item._dataBeginDay = "20261228"
        item.listed_dates = {"20261228"}
        post.return_value = Mock(json=lambda: {"status": False, "errorMsg": "未查询到数据(M0025)"})
        report = collect([item])
        self.assertEqual((report["failed"], report["no_service"], post.call_count), (1, 0, 2))
        self.assertEqual(report["cases"][item.code]["final"], {
            "stage": "getTrainRundays", "reason": "calendar_not_found",
            "query_date": "20261228", "source_code": "M0025",
        })
        exporter.exportTrainInfo.assert_not_called()

    def test_no_service_and_rate_limit_are_not_retried(self, post, get, exporter):
        def query(url, data):
            if data["trainCode"] == "C1001":
                return calendar("20261226", flag=0)
            response = requests.Response()
            response.status_code = 429
            raise ConnectionError("redacted") from requests.HTTPError(response=response)

        post.side_effect = query
        other = service("second")
        other.number = "D22"
        report = collect([service("first"), other])
        self.assertEqual((report["discovered"], report["exported"], report["retried"]), (2, 0, 0))
        self.assertEqual(report["reasons"], {"no_service": 1, "http_429": 1})
        self.assertEqual((report["failed"], report["no_service"]), (1, 1))
        self.assertEqual(post.call_count, 2)
        exporter.exportTrainInfo.assert_not_called()

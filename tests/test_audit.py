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


def primary(day, code="old", arrival="1000"):
    first = dict(stationTrainCode="C1001", dayDifference="0", stationName="长春",
                 stationTelecode="CCT", arriveTime="0800", startTime="0800", stopover_time="0",
                 runningTime="0", jiaolu_train_style="CRH5A", jiaolu_corporation_code="长春客运段")
    last = dict(first, stationName="延吉西", stationTelecode="YXL", arriveTime=arrival,
                startTime=arrival, runningTime="120")
    return response({"trainNo": code, "startTrainCode": "C1001", "startTrainDate": day,
                     "trainDetail": {"stopTime": [first, last]}})


def crgt(day, arrival="10:00", destination="延吉西"):
    departure = datetime.datetime.strptime(day + "0800", "%Y%m%d%H%M").replace(tzinfo=train.BEIJING)
    data = {"trainInfo": {"trainNumber": "C1001", "startTimeStamp": int(departure.timestamp())},
            "trainScheduleList": [
                dict(name="长春", arriveTime="08:00", startTime="08:00", addDay=0),
                dict(name=destination, arriveTime=arrival, startTime=arrival, addDay=0),
            ]}
    return Mock(json=lambda: {"code": 0, "data": data})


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
        post.side_effect = [calendar("20261228"), calendar("20261228"),
                            primary("20261226", code="new"), primary("20261228")]
        report = collect([item])
        self.assertEqual(report["reasons"], {"calendar_conflict": 1})
        self.assertEqual([c.kwargs["data"]["queryDate"] for c in post.call_args_list[:2]],
                         ["20261226", "20261227"])
        self.assertEqual(post.call_count, 4)
        self.assertEqual(report["cases"]["old"]["calendar_review"]["dates"],
                         {"20261226": "wrong_train", "20261227": "wrong_date"})
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["cases"]["old"]["final"]["active_dates"], ["20261228"])
        get.assert_not_called()
        exporter.exportTrainInfo.assert_not_called()

    def test_recover_only_verified_dates_and_reuse_primary(self, post, get, exporter):
        item = service("old")
        item.shared_number = True
        post.side_effect = [calendar("20261228"), calendar("20261228"), response({}),
                            primary("20261227"), crgt("20261227")]
        report = collect([item])
        self.assertEqual((report["recovered"], report["exported"], report["failed"]), (1, 1, 0))
        self.assertEqual(report["cases"]["old"]["calendar_review"]["dates"],
                         {"20261226": "empty_primary", "20261227": "verified"})
        self.assertEqual((item.rundays, item._beginDay, item.spend), (["20261227"], "20261227", 120))
        self.assertEqual(post.call_count, 5)
        get.assert_not_called()
        exporter.exportTrainInfo.assert_called_once_with(item)

    def test_reject_wrong_departure_and_different_stations(self, post, get, exporter):
        item = service("old")
        item.shared_number = True
        post.side_effect = [calendar("20261228"), calendar("20261228"),
                            primary("20261226"), crgt("20261227"),
                            primary("20261227"), crgt("20261227", destination="延吉")]
        report = collect([item])
        self.assertEqual(report["cases"]["old"]["calendar_review"]["dates"],
                         {"20261226": "crgt_wrong_departure", "20261227": "different_stops"})
        self.assertEqual(report["reasons"], {"calendar_conflict": 1})
        exporter.exportTrainInfo.assert_not_called()
        get.assert_not_called()

    def test_rate_limit_stops_further_checks_for_this_code(self, post, get, exporter):
        item = service("old")
        item.shared_number = True
        limited = requests.Response()
        limited.status_code = 429
        error = ConnectionError("redacted")
        error.__cause__ = requests.HTTPError(response=limited)
        post.side_effect = [calendar("20261228"), calendar("20261228"), primary("20261226"), error]
        report = collect([item])
        self.assertEqual(report["cases"]["old"]["calendar_review"]["dates"],
                         {"20261226": "http_429", "20261227": "skipped_after_limit"})
        self.assertEqual(post.call_count, 4)
        exporter.exportTrainInfo.assert_not_called()

    def test_one_code_cannot_export_two_different_schedules(self, post, get, exporter):
        item = service("old")
        item.shared_number = True
        post.side_effect = [calendar("20261228"), calendar("20261228"),
                            primary("20261226"), crgt("20261226"),
                            primary("20261227", arrival="1005"), crgt("20261227", arrival="10:05")]
        report = collect([item])
        self.assertEqual(item.rundays, ["20261226"])
        self.assertEqual(report["cases"]["old"]["calendar_review"]["dates"]["20261227"],
                         "different_schedule")
        self.assertEqual(item.timetable[-1]["arrive"], "10:00")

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

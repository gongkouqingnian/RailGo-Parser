import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import mongomock
import requests

from railgo.parser import pipe
from railgo.parser.db.mongo_sqlite import MongoSQLiteExporter
from railgo.parser.models.station import StationModel
from railgo.parser.models.train import TrainModel
from railgo.parser.parse import station, train
from railgo.parser.utils import client_web


def service():
    inst = TrainModel()
    inst.code = "5l0000T90100"
    inst.number = "T901"
    inst._beginDay = "20261228"
    inst.rundays = ["20261228"]
    return inst


def main_response(inst):
    first = dict(stationTrainCode="T901", dayDifference="0", stationName="上海虹桥",
                 arriveTime="1350", startTime="1350", stopover_time="0",
                 stationTelecode="AOH", runningTime="0", jiaolu_train_style="CR400BF-S",
                 jiaolu_corporation_code="上海客运段")
    last = dict(first, stationName="香港西九龙", stationTelecode="XJA",
                arriveTime="2156", startTime="2156", runningTime="486")
    return {"data": {"trainNo": inst.code, "trainDetail": {"stopTime": [first, last]}}}


class CollectionTests(unittest.TestCase):
    @patch.object(train, "updatePassTrain")
    @patch.object(train, "get")
    @patch.object(train, "post")
    def test_primary_needs_no_backup(self, post, get, update):
        inst = service()
        post.return_value.json.return_value = main_response(inst)
        train.getTrainMainDowngrade(train.getTrainMain(inst))
        self.assertEqual((inst.type, inst.spend, inst.car), ("高速", 486, "CR400BF-S"))
        get.assert_not_called()
        post.assert_called_once()

    @patch.object(train, "updatePassTrain")
    @patch.object(train, "get")
    @patch.object(train, "post")
    def test_wrong_code_uses_one_backup_without_running_time(self, post, get, update):
        inst = service()
        primary = main_response(inst)
        primary["data"]["trainNo"] = "other"
        post.return_value.json.return_value = primary
        first = dict(station_train_code="T901", arrive_day_diff="0", arrive_time="----",
                     start_time="13:50", station_name="上海虹桥", station_telecode="AOH",
                     stopover_time="----")
        last = dict(first, station_name="香港西九龙", station_telecode="XJA",
                    arrive_time="21:56", start_time="----")
        del last["station_train_code"]
        get.return_value.json.return_value = {"data": {"data": [first, last]}}
        train.getTrainMainDowngrade(train.getTrainMain(inst))
        self.assertEqual(inst.spend, 486)
        self.assertEqual(inst.timetable[0]["arrive"], "13:50")
        self.assertEqual(inst.timetable[-1]["depart"], "21:56")
        self.assertEqual(inst.numberFull, ["T901"])
        self.assertEqual(inst.car, "")
        self.assertEqual(TrainModel().timetable, [])
        get.assert_called_once()
        self.assertIn("train_no=5l0000T90100", get.call_args[0][0])

    @patch.object(train, "updatePassTrain")
    @patch.object(train, "post")
    def test_car_information_reused(self, post, update):
        inst = service()
        primary = main_response(inst)
        primary["data"]["trainDetail"]["stopTime"][0].update(
            train_style="CRH1_668", jiaolu_train_style="")
        car = {"content": {"data": {"carInfo": {"perHourSpeed": "250"}}}}
        post.side_effect = [Mock(json=lambda: primary), Mock(json=lambda: car)]
        train.getTrainMain(inst)
        self.assertIn("250km/h", inst.car)
        self.assertEqual(post.call_count, 2)

    @patch.object(station, "post")
    def test_bureau_list_once_per_batch(self, post):
        station.station_bureaus.cache_clear()
        self.addCleanup(station.station_bureaus.cache_clear)
        post.return_value.json.return_value = {"data": [
            {"station_telecode": "AOH", "bureau_code": "H"},
            {"station_telecode": "VNP", "bureau_code": "P"},
        ]}
        for code, bureau in [("AOH", "上局"), ("VNP", "京局")]:
            inst = StationModel()
            inst.telecode, inst.type = code, ["客"]
            self.assertEqual(station.getKyBureauBackup(inst).bureau, bureau)
        post.assert_called_once()

    @patch.object(train, "post")
    def test_empty_station_response_does_not_restart_route(self, post):
        self.addCleanup(train.STATION_MAP_CACHE.clear)
        post.return_value.json.return_value = {"data": []}
        inst = service()
        inst.timetable = [{"trainCode": "T901", "stationTelecode": "AOH", "day": 0}]
        train.getStopDistanceAndDiagram(inst)
        train.getStopDistanceAndDiagram(inst)
        post.assert_called_once()

    @patch.object(train, "post")
    def test_station_distance_is_reused_only_on_the_same_day(self, post):
        self.addCleanup(train.reset_station_cache)
        post.return_value.json.return_value = {"data": [{
            "station_train_code": "T901", "train_class_name": "高速", "distance": "56",
            "train_type_name": "管内", "jiaolu_train": "T901|A|B|C|D#",
        }]}
        for day in ("20261228", "20261228", "20261229"):
            inst = service()
            inst._beginDay = day
            inst.numberFull = [inst.number]
            inst.timetable = [{"trainCode": "T901", "stationTelecode": "AOH", "day": 0}]
            train.getStopDistanceAndDiagram(inst)
            self.assertEqual(inst.timetable[0]["distance"], 56)
            self.assertEqual(inst.diagram[0]["number"], "T901")
        self.assertEqual(post.call_count, 2)

    @patch.object(pipe, "EXPORTER")
    @patch.object(train, "updatePassTrain")
    @patch.object(train, "get")
    @patch.object(train, "post")
    def test_planner_only_fetches_calendar_and_primary_for_complete_train(
            self, post, get, update, exporter):
        inst = service()
        inst.batch_date = train.datetime.date(2026, 12, 14)
        inst._dataBeginDay = "20261228"
        calendar = {"data": {"running_list": [{"date": "20261228", "flag": "1"}]}}
        post.side_effect = [Mock(json=lambda: calendar), Mock(json=lambda: main_response(inst))]
        pipe.train(inst, Mock(), planner=True).result()
        exporter.exportTrainInfo.assert_called_once_with(inst)
        get.assert_not_called()
        self.assertEqual(post.call_count, 2)

    def test_buffered_visits_merge_aliases_and_preserve_type(self):
        with patch("railgo.parser.db.mongo_json.MongoClient", mongomock.MongoClient):
            db = MongoSQLiteExporter("unused")
        self.addCleanup(db.close)
        row = StationModel()
        row.telecode, row.telecodeAlias, row.type = "AOH", ["ALT"], ["货", "通"]
        db.exportStationInfo(row)
        visits = station.StationVisits()
        first, other = service(), service()
        other.number = "V1"
        with patch.object(station, "EXPORTER", db):
            visits.record("ALT", first, {"bureau": "上局", "belong": "上海站"})
            visits.record("ALT", first, None)
            visits.record("AOH", other, None)
            visits.flush()
        result = db.getStation("AOH")
        self.assertEqual(result["trainList"], ["T901", "V1"])
        self.assertEqual(result["type"], ["货", "客", "高"])
        self.assertEqual(result["bureau"], "上局")

    @patch.object(client_web.time, "sleep")
    @patch.object(client_web.requests.Session, "request")
    def test_retry_budget(self, request, sleep):
        request.side_effect = requests.Timeout()
        with self.assertRaises(ConnectionError):
            client_web.get("https://example.invalid")
        self.assertEqual(request.call_count, 3)
        request.reset_mock()
        response = requests.Response()
        response.status_code = 429
        request.side_effect = requests.HTTPError(response=response)
        with self.assertRaises(ConnectionError):
            client_web.post("https://example.invalid")
        request.assert_called_once()

    def test_export_failure_preserves_previous_batch(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch("railgo.parser.db.mongo_json.MongoClient", mongomock.MongoClient):
            path = Path(tmp) / "export" / "railgo.sqlite"
            db = MongoSQLiteExporter(path)
            db.clear()
            db.exportTrainInfo(service())
            db.export()
            db.clear()
            replacement = service()
            replacement.code = "replacement"
            db.exportTrainInfo(replacement)
            db.exportStationInfo({"telecode": "bad"})
            with self.assertRaises(KeyError):
                db.export()
            with closing(sqlite3.connect(path)) as conn:
                self.assertEqual(conn.execute("SELECT code FROM trains").fetchone(), ("5l0000T90100",))
            db.close()

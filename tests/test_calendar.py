import datetime
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import mongomock

from railgo.parser.db.mongo_sqlite import MongoSQLiteExporter
from railgo.parser.parse import train


def response(data):
    result = Mock()
    result.json.return_value = {"data": data}
    return result


def discover(schedule):
    def query(url):
        day = parse_qs(urlsplit(url).query)["depart_date"][0]
        return response([{"train_code": code, "ticket_no": number}
                         for code, number in schedule.get(day, [])])

    with patch.object(train, "TRAIN_KIND_KEYWORDS", ["T"]), \
            patch.object(train, "get", side_effect=query), patch.object(train.time, "sleep"):
        return list(train.getTrainList(datetime.date(2026, 12, 14)))


def calendar(inst, *days):
    values = [{"date": day, "flag": "1"} for day in days]
    with patch.object(train, "post", return_value=response({"running_list": values})):
        return train.getTrainRundays(inst)


class CalendarTests(unittest.TestCase):
    def test_switch_on_last_day(self):
        service = ("5l0000T90100", "T901")
        inst, = discover({"20261228": [service], "20261229": [("next", "T902")]})
        self.assertEqual(inst._dataBeginDay, "20261228")
        calendar(inst, "20261229", "20261228")
        self.assertEqual(inst._beginDay, "20261228")
        self.assertEqual(inst.rundays, ["20261228", "20261229"])
        with self.assertRaisesRegex(LookupError, "窗口内无开行计划"):
            calendar(inst, "20261213", "20261229")

    def test_today_only_and_repeated_discovery(self):
        service = ("code", "T1")
        inst, = discover({"20261214": [service], "20261215": [service]})
        calendar(inst, "20261214")
        self.assertEqual(inst._beginDay, "20261214")

    def test_same_number_keeps_separate_dates_and_rows(self):
        items = discover({"20261214": [("old", "T1")], "20261228": [("new", "T1")]})
        with tempfile.TemporaryDirectory() as folder, \
                patch("railgo.parser.db.mongo_json.MongoClient", mongomock.MongoClient):
            path = Path(folder) / "sample.sqlite"
            exporter = MongoSQLiteExporter(path)
            exporter.clear()
            for inst in items:
                exporter.exportTrainInfo(calendar(inst, "20261214", "20261228"))
            exporter.export()
            exporter.close()
            db = sqlite3.connect(path)
            try:
                rows = dict(db.execute("SELECT code, rundays FROM trains"))
            finally:
                db.close()
        self.assertEqual(rows, {"old": '["20261214"]', "new": '["20261228"]'})

    def test_incomplete_discovery_fails_batch(self):
        with patch.object(train, "get", side_effect=ConnectionError("中断")):
            with self.assertRaises(ConnectionError):
                list(train.getTrainList())

from contextlib import closing
from pathlib import Path
import json
import sqlite3

from railgo.parser.db.mongo_json import MongoJsonExporter


class MongoSQLiteExporter(MongoJsonExporter):
    def export(self):
        if not self.train_collection.find_one({}, {"_id": 1}):
            raise RuntimeError("未取得有效列车，取消导出")
        # 只在采集完成后替换数据。两张表共用一次事务，写入失败时保留上一批。
        Path(self.export_location).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.export_location)) as db, db:
            cursor = db.cursor()
            cursor.execute("CREATE TABLE IF NOT EXISTS trains(code TEXT PRIMARY KEY NOT NULL, number TEXT NOT NULL,numberFull TEXT NOT NULL,numberKind TEXT NOT NULL,bureau TEXT,bureauName TEXT,type TEXT,diagramType TEXT,runner TEXT,car TEXT,carOwner TEXT,diagram TEXT,timetable TEXT NOT NULL,spend INT NOT NULL,rundays TEXT NOT NULL,route TEXT,isFuxing INT);")
            cursor.execute("CREATE TABLE IF NOT EXISTS stations(telecode TEXT PRIMARY KEY NOT NULL,telecodeAlias TEXT,pinyin TEXT NOT NULL,pinyinTriple TEXT NOT NULL,tmism TEXT,tmismAlias TEXT,name TEXT NOT NULL,level TEXT,bureau TEXT,belong TEXT,province TEXT,city TEXT,sameCityStations TEXT,lines TEXT,type TEXT,trainList TEXT);")
            cursor.execute("DELETE FROM trains")
            cursor.execute("DELETE FROM stations")
            cursor.executemany(
                "INSERT INTO trains (code, number, numberFull, numberKind, bureau, bureauName, "
                "type, diagramType, runner, car, carOwner, diagram, timetable, spend, rundays, "
                "route, isFuxing) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self._train_row(d) for d in self.train_collection.find()),
            )
            cursor.executemany(
                "INSERT INTO stations (telecode, telecodeAlias, pinyin, pinyinTriple, tmism, "
                "tmismAlias, name, level, bureau, belong, province, city, sameCityStations, "
                "lines, type, trainList) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self._station_row(d) for d in self.station_collection.find()),
            )

    def _train_row(self, d):
        encode = self._serializeJSON
        return (
            d["code"], d["number"], encode(d["numberFull"]), d["numberKind"],
            d["bureau"], d["bureauName"], d["type"], d["diagramType"], d["runner"],
            d["car"], d["carOwner"], encode(d["diagram"]), encode(d["timetable"]),
            int(d["spend"]), encode(d["rundays"]), encode(d["route"]), int(d["isFuxing"]),
        )

    def _station_row(self, d):
        encode = self._serializeJSON
        return (
            d["telecode"], encode(d["telecodeAlias"]), d["pinyin"], d["pinyinTriple"],
            d["tmism"], encode(d["tmismAlias"]), d["name"], d["level"], d["bureau"],
            d["belong"], d["province"], d["city"], encode(d["sameCityStationList"]),
            encode(d["lines"]), encode(d["type"]), encode(d["trainList"]),
        )

    def _serializeJSON(self, obj):
        return json.dumps(obj, indent=None, separators=(",", ":"), ensure_ascii=False)

"""按内部代码统计本批 15 天的开行记录，包含缺数日期。"""
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path


def report(database, start):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("SQLite 校验失败")
        if not db.execute("SELECT 1 FROM stations LIMIT 1").fetchone():
            raise RuntimeError("缺少车站数据")
        counts = dict(db.execute("""
            SELECT day.value, count(DISTINCT trains.code)
            FROM trains, json_each(trains.rundays) AS day
            GROUP BY day.value
        """))

    print("| 北京日期 | 开行车次（按内部代码） |")
    print("| --- | ---: |")
    missing = []
    for offset in range(15):
        day = start + timedelta(days=offset)
        count = counts.get(day.strftime("%Y%m%d"), 0)
        print(f"| {day} | {count} |")
        if not count:
            missing.append(str(day))
    if missing:
        raise RuntimeError("以下日期没有开行记录，取消上传 " + "、".join(missing))


if __name__ == "__main__":
    report(Path(sys.argv[1]).resolve(), datetime.strptime(sys.argv[2], "%Y%m%d").date())

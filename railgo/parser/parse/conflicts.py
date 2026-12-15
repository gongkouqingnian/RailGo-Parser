"""对重查后仍冲突的同号车次，用两份指定日期的时刻逐日佐证。"""
import datetime
import time

from railgo.parser.collection import describe_failure
from railgo.parser.parse import train


def _verify_day(inst, day):
    data = train.fetch_primary(inst.number, day) or {}
    detail = data.get("trainDetail") or {}
    stops = detail.get("stopTime") or []
    if len(stops) < 2:
        return "empty_primary", None
    if data.get("trainNo") != inst.code or data.get("startTrainCode") != inst.number:
        return "wrong_train", None
    if data.get("startTrainDate") != day:
        return "wrong_date", None

    # 按内部代码查询的备用时刻在未开行日也可能存在，不能代替按日期查到的主时刻。
    primary = [(s["stationName"], s["arriveTime"], s["startTime"], int(s["dayDifference"]))
               for s in stops]
    response = train.fetch_crgt(inst.number, day)
    if response["code"] != 0 or not response.get("data"):
        return "crgt_unavailable", None
    info = response["data"]["trainInfo"]
    departure = datetime.datetime.fromtimestamp(info["startTimeStamp"], train.BEIJING)
    if info["trainNumber"] != inst.number or departure.strftime("%Y%m%d%H%M") != day + primary[0][2]:
        return "crgt_wrong_departure", None
    secondary = [(s["name"], s["arriveTime"].replace(":", ""), s["startTime"].replace(":", ""),
                  int(s["addDay"])) for s in response["data"]["trainScheduleList"]]
    if primary != secondary:
        return "different_stops", None
    return "verified", detail


def _signature(detail):
    # SQLite 每个内部代码只能保存一套时刻，逐站车次号和电报码也必须相同。
    return [(s["stationTelecode"], s["stationTrainCode"], s["stationName"],
             s["arriveTime"], s["startTime"], int(s["dayDifference"])) for s in detail["stopTime"]]


def recover_conflict(inst, visits, issue):
    outcomes = {}
    inst.calendar_review = {**issue.details, "dates": outcomes}
    template = signature = None
    for day in sorted(inst.listed_dates):
        time.sleep(0.05)
        try:
            reason, detail = _verify_day(inst, day)
            if detail is not None:
                current = _signature(detail)
                if template is None:
                    template, signature = detail, current
                elif current != signature:
                    reason = "different_schedule"
            outcomes[day] = reason
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as exc:
            outcomes[day] = describe_failure(exc)
            if outcomes[day] == "http_429":
                for pending in sorted(inst.listed_dates - outcomes.keys()):
                    outcomes[pending] = "skipped_after_limit"
                break

    if template is None:
        return False
    inst.rundays = [day for day, reason in outcomes.items() if reason == "verified"]
    inst._beginDay = inst.rundays[0]
    train.apply_primary(inst, template, visits)
    if not inst.timetable:
        for day in inst.rundays:
            outcomes[day] = "invalid_primary"
        inst.rundays = []
        return False
    train.assign_train_type(inst)
    return True

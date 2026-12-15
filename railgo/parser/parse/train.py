'''客运列车核心抓取'''
from railgo.config import *
from railgo.parser.models.train import TrainModel
from railgo.parser.collection import CollectionIssue
from railgo.parser.utils.client_app import *
from railgo.parser.utils.client_web import *
from railgo.parser.parse.station import *
from railgo.parser.utils.datafixer import *
import datetime
import time
from collections import defaultdict
from threading import Lock


WINDOW_DAYS = 15
BEIJING = datetime.timezone(datetime.timedelta(hours=8))


def getTrainList(batch_date=None):
    """按北京时间固定一次窗口，避免跨午夜后跳过一天。"""
    batch_date = batch_date or datetime.datetime.now(BEIJING).date()
    trains = {}
    numbers = {}
    for offset in range(WINDOW_DAYS):
        day = (batch_date + datetime.timedelta(days=offset)).strftime("%Y%m%d")
        for key in TRAIN_KIND_KEYWORDS:
            req = get(
                f"https://mobile.12306.cn/weixin/wxcore/queryTrain?ticket_no={key}&depart_date={day}")
            data = req.json()
            if data.get("status") is False:
                raise RuntimeError(f"车次列表查询失败 {day} {key}")
            for car in data["data"]:
                code = car["train_code"]
                if code not in trains:
                    inst = TrainModel()
                    inst.code = code
                    inst.number = car["ticket_no"]
                    inst.batch_date = batch_date
                    inst._dataBeginDay = day
                    trains[code] = inst
                    numbers[inst.number] = numbers.get(inst.number, 0) + 1
                trains[code].listed_dates.add(day)
            time.sleep(0.5)
        time.sleep(1)

    # 日历接口按票面号查询。先识别跨日期的同号不同码，再交给后续步骤。
    if not trains:
        raise RuntimeError("整个日期窗口的车次列表为空")
    for inst in trains.values():
        inst.shared_number = numbers[inst.number] > 1
        yield inst


def getTrainMap(inst):
    '''获取列车运行的地图坐标点'''
    req = post("https://mobile.12306.cn/wxxcx/wechat/main/getTrainMapLine", data={
        "version": "v2",
        "trainNo": inst.code
    })
    raw = req.json()
    if raw["data"] == {}:
        # 这辆车没有地图路径
        inst.route = []
        return inst

    res = []
    for pk in raw["data"].keys():
        res += raw["data"][pk]["line"]
    inst.route = res
    return inst


def _car_data(inst):
    # 缺失担当信息与特殊车型识别使用同一个响应，按车次实例复用。
    if not hasattr(inst, "_car_data"):
        try:
            result = post("https://mobile.12306.cn/wxxcx/openplatform-inner/miniprogram/wifiapps/appFrontEnd/v2/lounge/open-smooth-common/qrCode/getDeptByTrainCode",
                          data={"trainCode": inst.number, "reqType": "form"})
            inst._car_data = result.json()["content"]["data"] or {}
        except (KeyError, TypeError, ValueError, ConnectionError):
            inst._car_data = {}
    return inst._car_data


def getCarBackup(inst):
    data = _car_data(inst)
    inst.runner = inst.runner or data.get("deptName", "")
    inst.car = inst.car or data.get("carInfo", {}).get("trainStyle", "")
    return inst


def fetch_primary(number, day):
    payload = post(
        "https://mobile.12306.cn/wxxcx/wechat/main/travelServiceQrcodeTrainInfo",
        data={"trainCode": number, "startDay": day},
    ).json()
    if payload.get("status") is False:
        return {}
    return payload["data"]


def getTrainMain(inst, *, visits=None):
    """列车时刻表，担当段和车型。"""
    if not inst.rundays:
        raise LookupError
    data = fetch_primary(inst.number, inst._beginDay)
    detail = data.get("trainDetail") or {}
    # 主接口按票面号查，可能返回同号的另一套时刻。后续按内部代码补查。
    if not detail or (data.get("trainNo") and data["trainNo"] != inst.code):
        inst.primary_issue = "wrong_code" if detail else "empty_primary"
        return inst
    return apply_primary(inst, detail, visits)


def apply_primary(inst, detail, visits):
    """普通采集和冲突补采共用同一套时刻解析，不重复请求已核对的日期。"""
    try:
        reconnectionFlag = False
        origin = detail["stopTime"][0]
        inst.runner = origin.get("jiaolu_corporation_code", "")
        inst.carOwner = origin.get("jiaolu_dept_train", "")
        inst.car = origin.get("jiaolu_train_style", "")
        if "重联" in inst.car:
            reconnectionFlag = True
            inst.car = inst.car.replace("重联", "")
        elif inst.car == "" or inst.runner == "":
            inst = getCarBackup(inst)

        if inst.runner in BUREAU_KYD_MAP:
            if BUREAU_KYD_MAP[inst.runner] != inst.bureau:
                # 进一步修正乱维护的数据
                inst.bureau = BUREAU_KYD_MAP[inst.runner]
                inst.bureauName = BUREAU_SHORT_CODE[BUREAU_KYD_MAP[inst.runner]]

        if origin.get("corporation_code", "").startswith("U"):
            # 广东城际的信息由广铁代维护 信息方维护的内容不准
            inst.bureau = "U"
            inst.bureauName = "广东城际"
            inst.runner = ""
            if inst.diagramType == "":
                inst.diagramType = "管内"
            else:
                inst.diagramType = inst.diagramType.replace("直通","管内")
        trainset = detail.get("trainsetTypeInfo") or {}
        if trainset.get("trainsetTypeName"):
            inst.car = trainset["trainsetTypeName"]
            if "重联" in inst.car:
                reconnectionFlag = True
                inst.car = inst.car.replace("重联", "")

        inst.timetable = []
        tctemp = set()
        for x in detail["stopTime"]:
            inst.timetable.append({
                "trainCode": x["stationTrainCode"],
                "day": int(x["dayDifference"]),
                "arrive": x["arriveTime"][:2]+":"+x["arriveTime"][2:],
                "depart": x["startTime"][:2]+":"+x["startTime"][2:],
                "stopTime": int(x["stopover_time"]),
                "station": x["stationName"].replace(" ", ""),
                "stationTelecode": fix_ky_telecode(x["stationTelecode"]),
                "runTime": int(x["runningTime"])
            })
            tctemp.add(x["stationTrainCode"])
        inst.spend = inst.timetable[-1]["runTime"]
        inst.numberFull = sorted(tctemp)

        if "train_style" in origin:
            style = origin["train_style"]
            if style in CAR_STYLE_CODE_MAP:
                # 特判错误或复杂车型
                if "CRH380D" in inst.car and style == "CRH380A_556":
                    inst.car = "CRH380D (统型)"
                elif "CRH380B" in inst.car and style == "CRH380A_556":
                    inst.car = "CRH380B"
                elif "CRH1E" in inst.car and style == "CRH2E_110":
                    inst.car = "CRH1E-NG"
                elif "CRH2A" in inst.car and style == "CRH3A_613":
                    inst.car = "CRH2A (统型)"
                elif style == "CRH1_668":
                    speed = _car_data(inst).get("carInfo", {}).get("perHourSpeed")
                    inst.car = "CRH1A (250km/h,后期型)" if speed and speed != "200" else "CRH1A (200km/h,早期型)"
                elif style == "CRH1A-A_596":
                    capacity = _car_data(inst).get("carInfo", {}).get("carCapacity")
                    inst.car = "CRH1A-A (多一等座后期型)" if capacity and capacity != "596" else "CRH1A-A (多一等座前期型)"
                else:
                    inst.car = CAR_STYLE_CODE_MAP[style]

            if reconnectionFlag:
                inst.car += " 重联"
        if inst.car in CAR_STYLE_NAME_MAP:  # 普速
            inst.car = CAR_STYLE_NAME_MAP[inst.car]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        # 不能把解析到一半的站序当作完整时刻表。
        inst.primary_issue = "invalid_primary"
        LOGGER.warning("%s 主时刻不完整，转按内部代码补查 %s", inst.number, exc)
        inst.timetable = []
        return inst

    # 完整解析后再更新站表，避免部分时刻被拒绝后仍残留途经车次。
    for x, stop in zip(detail["stopTime"], inst.timetable):
        if " " in x["stationName"]:
            kyLooplineStationMerge(stop["stationTelecode"], stop["station"])
        affiliation = None
        parts = (x.get("station_corporation_code") or "").split("#")
        if len(parts) >= 2 and parts[0] in BUREAU_SHORT_CODE:
            affiliation = station_affiliation(BUREAU_SHORT_CODE[parts[0]], parts[1])
        updatePassTrain(stop["stationTelecode"], inst, visits, affiliation)
    return inst


def _clock_minutes(value):
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _backup_stops(rows):
    # 部分新车次没有 running_time，用始发时刻和到达日差还原累计分钟。
    origin = _clock_minutes(rows[0]["start_time"])
    # 备用接口可能仅在首站或换号站提供车次号。
    number = rows[0]["station_train_code"]
    for index, row in enumerate(rows):
        number = row.get("station_train_code") or number
        day = int(row["arrive_day_diff"])
        running = row.get("running_time")
        if running and running != "----":
            minutes = _clock_minutes(running)
        elif index == 0:
            minutes = 0
        else:
            minutes = day * 1440 + _clock_minutes(row["arrive_time"]) - origin
        stop = row["stopover_time"]
        # 首站无到达、末站无出发时与主时刻表的端点表示保持一致。
        arrive, depart = row["arrive_time"], row["start_time"]
        if index == 0 and arrive == "----":
            arrive = depart
        if index == len(rows) - 1 and depart == "----":
            depart = arrive
        yield {
            "trainCode": number,
            "day": day,
            "arrive": arrive,
            "depart": depart,
            "station": row["station_name"].replace(" ", ""),
            "stationTelecode": fix_ky_telecode(row["station_telecode"]),
            "stopTime": int(stop.replace("分钟", "")) if "分钟" in stop else 0,
            "runTime": minutes,
        }


def assign_train_type(inst):
    inst.numberKind = "" if inst.number[0].isdigit() else inst.number[0]
    if not inst.type:
        inst.type = {"D": "动车", "C": "动车", "S": "市域"}.get(inst.numberKind, "")
        if train_is_high_speed(inst):
            inst.type = "高速"


def getTrainMainDowngrade(inst, *, include_type=True, visits=None):
    """仅在主时刻缺失或需要查车种时访问备用接口。"""
    assign_train_type(inst)
    if len(inst.timetable) >= 2 and (inst.type or not include_type):
        return inst

    day = datetime.datetime.strptime(inst._beginDay, "%Y%m%d").date()
    rows = get(
        f"https://mobile.12306.cn/weixin/wxcore/queryByTrainNo?train_no={inst.code}&depart_date={day}"
    ).json()["data"]["data"]
    if len(rows) < 2:
        if len(inst.timetable) >= 2:
            return inst
        raise CollectionIssue("empty_timetable", f"{inst.number} ({inst.code}) 备用时刻不足两站")

    if len(inst.timetable) < 2:
        inst.timetable = list(_backup_stops(rows))
        inst.numberFull = sorted({stop["trainCode"] for stop in inst.timetable})
        inst.spend = inst.timetable[-1]["runTime"]
        for stop in inst.timetable:
            updatePassTrain(stop["stationTelecode"], inst, visits)

    if not inst.type and include_type:
        inst.type = rows[0]["train_class_name"]
        if inst.type not in ("高速", "动车") and rows[0]["service_type"] != "0":
            inst.type = "新空调" + inst.type
    return inst


def getTrainRundays(inst, *, query_date=None):
    '''获取未来列车运行计划'''
    query_date = query_date or inst._dataBeginDay
    payload = post("https://mobile.12306.cn/wxxcx/wechat/bigScreen/queryTrainDiagram", data={
        "queryDate": query_date,
        "trainCode": inst.number
    }).json()

    # 接口查无数据时可能不返回 data，与有效日历中没有开行标记分开统计。
    if not isinstance(payload, dict):
        raise TypeError("日历响应格式错误")
    j = payload.get("data")
    if not j and payload.get("status") is False and "(M0025)" in (payload.get("errorMsg") or ""):
        raise CollectionIssue("calendar_not_found", f"{inst.number} ({inst.code}) 日历未查到",
                              query_date=query_date, source_code="M0025")
    if not j or not j.get("running_list"):
        raise CollectionIssue("empty_calendar", f"{inst.number} ({inst.code}) 缺少开行日历",
                              query_date=query_date)

    # 同号多码时只保留列表明确关联的日期，避免把换图两侧的时刻混用。
    # 其余车次完整保留接口日历，窗口只用于选取查询时刻表的日期。
    active = {item["date"] for item in j["running_list"] if item["flag"] in ("1", 1)}
    inst.rundays = sorted(active & inst.listed_dates if inst.shared_number else active)
    start = inst.batch_date or datetime.datetime.now(BEIJING).date()
    first = start.strftime("%Y%m%d")
    end = (start + datetime.timedelta(days=WINDOW_DAYS)).strftime("%Y%m%d")
    inst._beginDay = next((day for day in inst.rundays if first <= day < end), None)
    if inst._beginDay is None:
        days = sorted(day for day in active if first <= day < end)
        reason = "calendar_conflict" if days else "no_service"
        raise CollectionIssue(reason, f"{inst.number} ({inst.code}) 窗口内无开行计划",
                              query_date=query_date, active_dates=days)

    inst.bureau = j.get("bureau_code", "")
    inst.bureauName = BUREAU_SHORT_CODE.get(inst.bureau, "未知")
    return inst


# 原有工作线程可能同时遇到同站同日。只让首个请求填充该项缓存。
_station_locks = defaultdict(Lock)


def reset_station_cache():
    _station_locks.clear()
    STATION_MAP_CACHE.clear()
    STATION_DIAGRAM_CACHE.clear()


def _load_station(day, telecode):
    response = post(
        f"https://mobile.12306.cn/wxxcx/wechat/bigScreen/queryTrainByStation?train_start_date={day}&train_station_code={telecode}")
    result = {}
    for row in response.json().get("data") or []:
        diagram = []
        for item in row["jiaolu_train"].split("#"):
            if item:
                fields = item.split("|")
                diagram.append({
                    "number": fields[0].split("/")[0],
                    "from": fields[1:3],
                    "to": fields[3:5],
                })
        for leg in diagram:
            STATION_DIAGRAM_CACHE[day, leg["number"]] = diagram

        kind = row["train_class_name"]
        if kind not in ("高速", "动车"):
            if row["service_type"] != "0":
                kind = "新空调" + kind
            kind = kind.replace("快慢", "普慢")
        result[row["station_train_code"]] = (
            int(row["distance"]), row["train_type_name"], kind)
    return result


def getStopDistanceAndDiagram(inst):
    """按经停日和车站复用里程及交路。"""
    start = datetime.datetime.strptime(inst._beginDay, "%Y%m%d")
    for stop in inst.timetable:
        telecode = restore_ky_telecode(stop["stationTelecode"])
        day = (start + datetime.timedelta(days=stop["day"])).strftime("%Y%m%d")
        key = (day, telecode)
        with _station_locks[key]:
            if key not in STATION_MAP_CACHE:
                # 空响应也记入本批缓存，缺失里程交由备用接口补齐。
                STATION_MAP_CACHE[key] = _load_station(day, telecode)
            rows = STATION_MAP_CACHE[key]

        info = rows.get(stop["trainCode"])
        if info is None:
            info = next((rows[n] for n in inst.numberFull if n in rows), None)
        if info is None:
            continue
        distance, diagram_type, kind = info
        stop["distance"] = distance
        if not inst.diagramType and not inst.number.startswith("S"):
            inst.diagramType = diagram_type.replace("管内", "局管")
        if not inst.diagram:
            for number in inst.numberFull:
                if (day, number) in STATION_DIAGRAM_CACHE:
                    inst.diagram = STATION_DIAGRAM_CACHE[day, number]
                    break
        inst.type = inst.type or kind
    return inst


def fetch_crgt(number, day):
    return post("https://tripapi.ccrgt.com/crgt/trip-server-app/wx/train/getTrainInfoNode", json={
        "params": {"trainNumber": number, "date": datetime.datetime.strptime(day, "%Y%m%d").date().isoformat()},
        "isSign": 0, "token": "", "cguid": "", "sign": "",
    }).json()


def getTrainDistanceCRGT(inst):
    '''国铁吉讯：获取列车运行里程'''
    for x in inst.timetable[1:]:
        if int(x.get("distance", 0)) == 0:
            break
    else:
        return inst

    try:
        d = fetch_crgt(inst.number, inst._beginDay)
        ds = d["data"]["trainScheduleList"]
        if d["code"] != 0:
            return inst

        distance_cache = [0]
        for x in range(len(inst.timetable)):
            if x != 0:
                distance_cache.append(ds[x]["miles"] + distance_cache[x-1])
            i = inst.timetable[x]
            if i.get("distance", 0) == 0 and x != 0:
                i["distance"] = distance_cache[x]
            inst.timetable[x] = i
    except:
        LOGGER.warning(f"{inst.number} ({inst.code}) 里程信息不完整")
    return inst


def getSpeed(inst):
    '''里程信息得出后复算速度'''
    for x in range(1, len(inst.timetable)):
        try:
            inst.timetable[x]["speed"] = (float(inst.timetable[x]["distance"]) - float(inst.timetable[x-1]["distance"])) / (
                (inst.timetable[x]["runTime"] - inst.timetable[x-1]["runTime"]) / 60)
        except:
            inst.timetable[x]["speed"] = -1
    return inst

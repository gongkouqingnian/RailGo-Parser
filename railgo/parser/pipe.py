'''核心的任务队列（待完善）'''
from railgo.config import *
from railgo.parser.parse import *
from railgo.parser.parse.train import *
from railgo.parser.parse.conflicts import recover_conflict
from railgo.parser.parse.station import *
from functools import wraps
from railgo.parser.collection import CollectionIssue, describe_failure, collect_batch, write_report
import time
import datetime
import tqdm
import tqdm_logging_wrapper as tqdl
import sys


def task(f):
    @wraps(f)
    def wraptask(*args, **kwargs):
        return PIPE_POOL.submit(f, *args, **kwargs)
    return wraptask


@task
def train(inst, pbar, planner=False, visits=None, retry_stage=None):
    processors = TIMETABLE_PROCESSORS if planner else PIPE_TRAIN_PROCESSORS
    if retry_stage == "getTrainMainDowngrade":
        # 日历已成功，按内部代码补查时无需重复请求日历和票面号时刻。
        processors = [retry_stage]
    LOGGER.info(f"{inst.number} ({inst.code}) 车次接收")
    for x in processors:
        LOGGER.debug(f"{inst.number} ({inst.code})执行抓取 {x}")
        try:
            if x == "getTrainRundays" and retry_stage:
                # 同号换线时，另一条已发现日期可能对应不同的日历响应。
                try:
                    inst = getTrainRundays(inst, query_date=max(inst.listed_dates))
                except CollectionIssue as issue:
                    if planner and issue.reason == "calendar_conflict" and recover_conflict(inst, visits, issue):
                        # 补采已解析核验通过的主时刻，不能再经过普通主备查询。
                        break
                    raise
            elif x == "getTrainMain":
                inst = getTrainMain(inst, visits=visits)
            elif x == "getTrainMainDowngrade":
                inst = getTrainMainDowngrade(inst, include_type=not planner, visits=visits)
            else:
                inst = eval(x)(inst)
        except Exception as exc:
            if x == "getTrainMain":
                inst.timetable = []
                inst.primary_issue = describe_failure(exc)
                LOGGER.warning("%s 主接口失败，转备用时刻 %s", inst.number, exc)
            elif x in TIMETABLE_PROCESSORS:
                LOGGER.warning("%s (%s) 流程 %s 错误 %s", inst.number, inst.code, x, exc)
                details = exc.details if isinstance(exc, CollectionIssue) else {}
                return {"stage": x, "reason": describe_failure(exc), **details}
            else:
                LOGGER.warning("%s 附加信息 %s 获取失败 %s", inst.number, x, exc)
        time.sleep(0.05)

    for x in PIPE_TRAIN_EXPORTERS:
        eval(x)(inst)
    pbar.update(1)
    LOGGER.info(f"{inst.number} ({inst.code}) 车次完成")
    time.sleep(0.02)


@task
def station(inst, pbar):
    LOGGER.info(f"{inst.name} ({inst.telecode}) 车站接收")

    for x in PIPE_STATION_PROCESSORS:
        LOGGER.debug(f"{inst.name} ({inst.telecode}) 执行抓取 {x}")
        try:
            inst = eval(x)(inst)
        except LookupError:
            LOGGER.info(f"{inst.name} ({inst.telecode}) 车站流程 {x} 错误：{sys.exc_info()[1]}")
            return
        except Exception as e:
            # 防御不同步
            LOGGER.exception(e)
            LOGGER.critical(f"{inst.name} ({inst.telecode}) 车站抓取有误")
            return

    for x in PIPE_STATION_EXPORTERS:
        eval(x)(inst)
    pbar.update(1)
    LOGGER.info(f"{inst.name} ({inst.telecode}) 车站完成")
    time.sleep(0.02)


def init_train(batch_date, planner=False):
    items = list(getTrainList(batch_date))
    visits = StationVisits() if planner else None
    with tqdm.tqdm(total=len(items), desc="遍历列车", unit="次", file=sys.stdout) as pbar:
        with tqdl.wrap_logging_for_tqdm(pbar, logger=LOGGER):
            if planner:
                def submit(item, stage):
                    return train(item, pbar, planner=True, visits=visits, retry_stage=stage)

                report = collect_batch(items, submit)
            else:
                tasks = [train(item, pbar) for item in items]
                for pending in tasks:
                    pending.result()
    if planner:
        visits.flush()
        return report


def init_stations(planner=False):
    station_bureaus.cache_clear()
    reset_station_cache()
    if planner:
        # stationTogether 已写入两份基础站表并合并电报码，无需逐站请求附加信息。
        for _ in stationTogether():
            pass
        return
    with tqdm.tqdm(total=0, desc="遍历车站", unit="个", file=sys.stdout) as pbar:
        with tqdl.wrap_logging_for_tqdm(pbar, logger=LOGGER):
            tasks = []
            for item in stationTogether():
                pbar.total += 1
                tasks.append(station(item, pbar))
            for pending in tasks:
                pending.result()


def launchMainPipe(planner=False):
    if planner:
        LOGGER.setLevel(logging.WARNING)
    ts = time.time()
    batch_date = datetime.datetime.now(BEIJING).date()
    try:
        init_stations(planner)
        report = init_train(batch_date, planner)
        if planner:
            write_report(batch_date, report)
        EXPORTER._stationFinal()
        EXPORTER.export()
        LOGGER.info("全库导出成功，本批耗时 %.1f 秒", time.time() - ts)
    finally:
        PIPE_POOL.shutdown(wait=True)
        EXPORTER.close()

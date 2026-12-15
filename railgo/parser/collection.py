"""按内部代码核对规划批次，保留失败与同号多码的证据。"""
import json
from collections import Counter
from pathlib import Path


class CollectionIssue(LookupError):
    def __init__(self, reason, message, **details):
        super().__init__(message)
        self.reason = reason
        self.details = details


def describe_failure(exc):
    # 报告只存原因标识，避免把请求地址、响应正文和认证信息写入产物。
    response = getattr(exc.__cause__, "response", None)
    if response is not None:
        return f"http_{response.status_code}"
    return exc.reason if isinstance(exc, CollectionIssue) else type(exc).__name__


def collect_batch(items, submit):
    tasks = [(item, submit(item, None)) for item in items]
    failures = {}
    for item, future in tasks:
        issue = future.result()
        if issue:
            failures[item.code] = issue

    # 只补一次缺数据或有冲突的响应。传输层已有重试预算，不再重发限流和网络错误。
    retryable = {"empty_calendar", "calendar_not_found", "calendar_conflict", "empty_timetable",
                 "KeyError", "TypeError", "IndexError", "JSONDecodeError", "ValueError"}
    retries = {}
    for item in items:
        issue = failures.get(item.code)
        if issue and issue["reason"] in retryable:
            retries[item.code] = submit(item, issue["stage"])
    remaining = failures.copy()
    for code, future in retries.items():
        issue = future.result()
        if issue:
            remaining[code] = issue
        else:
            del remaining[code]

    cases = {}
    for item in items:
        code = item.code
        if code not in failures and not item.shared_number:
            continue
        cases[code] = {
            "number": item.number,
            "listed_dates": sorted(item.listed_dates),
            "shared_number": item.shared_number,
            "first": failures.get(code),
            "retried": code in retries,
            "final": remaining.get(code),
            "primary_issue": item.primary_issue,
        }
        if item.calendar_review is not None:
            cases[code]["calendar_review"] = item.calendar_review
    reasons = Counter(issue["reason"] for issue in remaining.values())
    return {
        "discovered": len(items),
        "first_pass": len(items) - len(failures),
        "retried": len(retries),
        "recovered": len(failures) - len(remaining),
        "exported": len(items) - len(remaining),
        "no_service": reasons["no_service"],
        "failed": len(remaining) - reasons["no_service"],
        "reasons": dict(reasons),
        "cases": cases,
    }


def write_report(batch_date, report):
    path = Path("export/collection.json")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"batch_date": batch_date.strftime("%Y%m%d"), **report},
                               ensure_ascii=False), encoding="utf-8")

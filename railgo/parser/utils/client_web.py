"""公开查询接口共用的超时和重试策略。"""
import time
from threading import local

import requests

from railgo.config import LOGGER


_worker = local()


def _session():
    # 每个工作线程独享连接池，避免在不同线程间共享可变的请求状态。
    if not hasattr(_worker, "session"):
        _worker.session = requests.Session()
    return _worker.session


def _request(method, url, **kwargs):
    # 不在调用层叠加重试。明确的客户端错误（含限流）直接交给上层处理。
    for attempt in range(3):
        try:
            session = _session()
            # 原先各次查询相互独立，只复用连接，不继承上次响应设置的 Cookie。
            session.cookies.clear()
            response = session.request(method, url, timeout=(10, 30), **kwargs)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else None
            retryable = status in {500, 502, 503, 504} or isinstance(
                exc, (requests.Timeout, requests.ConnectionError)
            )
            if not retryable or attempt == 2:
                raise ConnectionError(f"查询失败 {method} {url} {exc}") from exc
            delay = 5 * (attempt + 1)
            LOGGER.warning("查询失败，%s 秒后重试 %s", delay, url)
            time.sleep(delay)


def get(url, headers=None, data=None):
    return _request("GET", url, headers=headers, data=data)


def post(url, headers=None, json=None, data=None):
    return _request("POST", url, headers=headers, json=json, data=data)

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


BASE_URL = "https://www.binance.com/bapi/futures/v1/friendly/future/copy-trade"
MILLISECONDS_PER_DAY = 86_400_000
MAX_HISTORY_REQUESTS = 15


class BinanceError(RuntimeError):
    pass


class OperationDataUnavailable(BinanceError):
    """接口无法提供可验证的公开操作记录。"""


@dataclass(frozen=True)
class BinanceOperationsSnapshot:
    detail: dict[str, Any]
    order_rows: list[dict[str, Any]]
    total: int
    index_value: str | None


class BinanceClient:
    def __init__(
        self,
        portfolio_id: str,
        *,
        timeout: float = 8,
        max_attempts: int = 3,
    ) -> None:
        self.portfolio_id = portfolio_id
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 YingCapitalOperationMonitor/2.0",
            "clienttype": "web",
            "Origin": "https://www.binance.com",
            "Referer": (
                "https://www.binance.com/zh-CN/copy-trading/lead-details/"
                f"{portfolio_id}"
            ),
        }

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{BASE_URL}/{path}"
        data: bytes | None = None
        if method == "GET":
            query = urllib.parse.urlencode({"portfolioId": self.portfolio_id})
            url = f"{url}?{query}"
        elif payload is not None:
            data = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        last_error: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            request = urllib.request.Request(
                url=url,
                data=data,
                headers=self.headers,
                method=method,
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    result = json.loads(response.read().decode("utf-8"))
                if isinstance(result, dict) and result.get("code") == "11012005":
                    last_error = BinanceError("HTTP 200，币安 code=11012005（系统繁忙）")
                elif (
                    not isinstance(result, dict)
                    or result.get("success") is not True
                    or result.get("code") != "000000"
                ):
                    raise BinanceError(
                        "币安接口返回失败（HTTP 200）："
                        f"code={getattr(result, 'get', lambda *_: None)('code')} "
                        f"message={getattr(result, 'get', lambda *_: None)('message')}"
                    )
                else:
                    return result.get("data")
            except urllib.error.HTTPError as error:
                last_error = error
                if error.code not in {429, 500, 502, 503, 504}:
                    break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
                last_error = error

            if attempt < self.max_attempts:
                time.sleep(2 ** (attempt - 1))

        raise BinanceError(f"币安接口请求失败：{last_error}") from last_error

    def fetch_operations(
        self,
        *,
        lookback_days: int = 7,
        page_size: int = 100,
        end_time_ms: int | None = None,
    ) -> BinanceOperationsSnapshot:
        detail = self._request("GET", "lead-portfolio/detail")
        if not isinstance(detail, dict):
            raise BinanceError("币安项目详情格式无效")
        if str(detail.get("leadPortfolioId")) != self.portfolio_id:
            raise BinanceError("币安返回了不匹配的项目 ID")

        end_time = end_time_ms if end_time_ms is not None else int(time.time() * 1000)
        calls = 0

        def read_window(start: int, end: int) -> tuple[list[dict], int, str | None]:
            nonlocal calls
            calls += 1
            if calls > MAX_HISTORY_REQUESTS:
                raise OperationDataUnavailable("操作记录超过查询预算；未推进状态")
            data = self._request(
                "POST", "lead-portfolio/order-history",
                {"portfolioId": self.portfolio_id, "startTime": start, "endTime": end,
                 "pageNumber": 1, "pageSize": page_size},
            )
            if not isinstance(data, dict):
                raise OperationDataUnavailable("最新操作记录 data 为空或格式无效")
            rows, total = data.get("list"), data.get("total")
            if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
                    or type(total) is not int or total < len(rows)):
                raise OperationDataUnavailable("操作记录 list 或 total 无效")
            index = data.get("indexValue")
            return rows, total, str(index) if index is not None else None

        def complete(start: int, end: int) -> tuple[list[dict], int, str | None]:
            rows, total, index = read_window(start, end)
            if len(rows) == total:
                return rows, total, index
            if end - start <= 2:
                raise OperationDataUnavailable("同一时间段操作过密，无法验证完整性")
            middle = (start + end) // 2
            # The public endpoint's cursor pages did not reproduce the full first-page
            # result. Overlap the window boundary by 1 ms and reconcile the union
            # against the endpoint's count and the parent sample, or fail closed.
            left, _, _ = complete(start, middle + 1)
            right, _, _ = complete(middle, end)
            key = lambda row: json.dumps(row, sort_keys=True, separators=(",", ":"))
            combined = {key(row): row for row in left + right}
            if len(combined) != total or not all(key(row) in combined for row in rows):
                raise OperationDataUnavailable("分段结果与币安总数或首段样本不一致；未推进状态")
            return list(combined.values()), total, index

        rows, total, index = complete(end_time - lookback_days * MILLISECONDS_PER_DAY, end_time)
        return BinanceOperationsSnapshot(detail, rows, total, index)

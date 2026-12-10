from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from .binance import BinanceClient, BinanceError, BinanceOperationsSnapshot, MILLISECONDS_PER_DAY
from .config import Settings
from .models import ACTION_LABELS, decimal_text, decimal_value, parse_orders


LOGGER = logging.getLogger(__name__)
BEIJING = ZoneInfo("Asia/Shanghai")
WINDOW_DAYS = 7
MARKET = re.compile(r"[A-Z0-9][A-Z0-9_.-]{0,31}")
ORDER_TYPES = {"LIMIT", "MARKET", "STOP", "STOP_MARKET", "TAKE_PROFIT", "TAKE_PROFIT_MARKET", "TRAILING_STOP_MARKET", "LIQUIDATION"}
SIDES = {"BUY", "SELL"}
POSITIONS = {"LONG", "SHORT", "BOTH"}


def _iso(ms: int, tz=timezone.utc) -> str:
    return datetime.fromtimestamp(ms / 1000, tz).isoformat(timespec="milliseconds")


def _millis(value) -> int | None:
    if type(value) is int and 0 < value < 10**15:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}", value) and int(value) > 0:
        return int(value)
    return None


def _decimal(value) -> str | None:
    number = decimal_value(value, default=Decimal("NaN"))
    if not number.is_finite() or len(number.as_tuple().digits) > 40 or abs(number.adjusted()) > 40:
        return None
    return decimal_text(number)


def _public_records(snapshot: BinanceOperationsSnapshot, start_ms: int, end_ms: int) -> tuple[list[dict], int]:
    rows = {}
    rejected = 0
    for raw in snapshot.order_rows:
        # Explicit allowlist: do not copy raw detail, order fields, account IDs or error text.
        order_time = _millis(raw.get("orderTime"))
        update_time = _millis(raw.get("orderUpdateTime"))
        trade_time = update_time or order_time
        if trade_time is None:
            rejected += 1
            continue
        if not start_ms <= trade_time <= end_ms:
            continue
        symbol = raw.get("symbol")
        if not isinstance(symbol, str) or not MARKET.fullmatch(symbol):
            rejected += 1
            continue
        def asset(field):
            value = raw.get(field)
            return value if isinstance(value, str) and MARKET.fullmatch(value) else None

        def label(field, allowed):
            value = raw.get(field)
            return value if isinstance(value, str) and value in allowed else "UNKNOWN"

        row = {
            "symbol": symbol,
            "baseAsset": asset("baseAsset"),
            "quoteAsset": asset("quoteAsset"),
            "side": label("side", SIDES),
            "positionSide": label("positionSide", POSITIONS),
            "type": label("type", ORDER_TYPES),
            "executedQty": _decimal(raw.get("executedQty")),
            "avgPrice": _decimal(raw.get("avgPrice")),
            "orderTime": order_time,
            "orderUpdateTime": update_time,
        }
        if row["executedQty"] is None or row["avgPrice"] is None:
            rejected += 1
            continue
        parsed = parse_orders([row])
        if not parsed:
            rejected += 1
            continue
        order = parsed[0]
        rows[order.fingerprint] = {
            **row,
            "trade_time_ms": trade_time,
            "trade_time_field": "orderUpdateTime" if update_time else "orderTime",
            "trade_time_utc": _iso(trade_time),
            "trade_time_beijing": _iso(trade_time, BEIJING),
            "operation": ACTION_LABELS[order.action],
        }
    return sorted(rows.values(), key=lambda row: (row["trade_time_ms"], row["orderTime"]), reverse=True), rejected


def export_feed(settings_list: tuple[Settings, ...], path: Path) -> tuple[int, dict[str, BinanceOperationsSnapshot]]:
    if not settings_list:
        raise ValueError("No configured traders")
    end_ms = time.time_ns() // 1_000_000
    start_ms = end_ms - WINDOW_DAYS * MILLISECONDS_PER_DAY
    traders = []
    complete_snapshots = {}
    for settings in settings_list:
        try:
            snapshot = BinanceClient(settings.portfolio_id).fetch_operations(end_time_ms=end_ms)
            if snapshot.detail.get("portfolioType") != "PUBLIC":
                raise BinanceError("Portfolio is not confirmed public")
            records, rejected = _public_records(snapshot, start_ms, end_ms)
            status = "partial" if records and rejected else "error" if rejected else "ok"
            error_code = "invalid_records" if rejected else None
            if status == "ok":
                complete_snapshots[settings.portfolio_id] = snapshot
        except BinanceError as error:
            LOGGER.warning("Public feed: portfolio %s unavailable (%s)", settings.portfolio_id, type(error).__name__)
            records, status, error_code = [], "error", "source_unavailable"
        finished = _iso(time.time_ns() // 1_000_000)
        LOGGER.info("Public feed: portfolio %s status=%s records=%d", settings.portfolio_id, status, len(records))
        traders.append({
            "portfolio_id": settings.portfolio_id,
            "nickname": settings.trader_name,
            "collection_status": status,
            "error_code": error_code,
            "collection_finished_at": finished,
            "data_updated_at": finished if status != "error" else None,
            "latest": records[0] if records else None,
            "history_7d": records if status != "error" else None,
        })
    statuses = {trader["collection_status"] for trader in traders}
    status = next(iter(statuses)) if len(statuses) == 1 else "partial"
    updated_ms = time.time_ns() // 1_000_000
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 1,
        "source": "Binance public copy-trading order-history",
        "timezone": "Asia/Shanghai",
        "updated_at": _iso(updated_ms),
        "updated_at_beijing": _iso(updated_ms, BEIJING),
        "collection_status": status,
        "window_start_at": _iso(start_ms),
        "window_end_at": _iso(end_ms),
        "traders": traders,
    }, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return int(status != "ok"), complete_snapshots

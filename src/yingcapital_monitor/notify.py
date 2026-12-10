from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import Settings
from .models import ACTION_LABELS, TradeEvent, decimal_text


def _format_order_time(milliseconds: int, timezone_name: str) -> str:
    try:
        selected_timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        selected_timezone = timezone.utc
    value = datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
    return value.astimezone(selected_timezone).isoformat(timespec="seconds")


def render_event(event: TradeEvent, settings: Settings, *, observed_at: str | None = None) -> str:
    action = ACTION_LABELS[event.action]
    if event.action in {"BUY_DIRECTION", "SELL_DIRECTION"}:
        operation_text = f"{action}（开平待确认）"
    elif event.action == "DIRECTION_UNCONFIRMED":
        side_label = "买入" if event.side == "BUY" else "卖出"
        possibilities = "开多或平空" if event.side == "BUY" else "开空或平多"
        operation_text = (
            f"{action}（{side_label}；公开记录无法确认{possibilities}）"
        )
    else:
        operation_text = action
    age_text = "未知"
    if observed_at:
        age = datetime.fromisoformat(observed_at).timestamp() - event.operation_time / 1000
        if age >= 0:
            age_text = f"{int(age)} 秒"
    quote_asset = event.quote_asset or "USDT"
    notional_value = event.executed_qty * event.avg_price
    return chr(10).join(
        [
            f"【{settings.trader_name}】{action}提醒",
            f"交易员：{settings.trader_name}",
            f"交易对：{event.symbol}",
            f"操作方向：{operation_text}",
            f"成交价格：{decimal_text(event.avg_price)} {quote_asset}",
            f"成交数量：{decimal_text(event.executed_qty)}",
            f"成交价值：{decimal_text(notional_value)} {quote_asset}",
            f"订单类型：{event.order_type}",
            f"已实现盈亏：{decimal_text(event.total_pnl)} {quote_asset}",
            f"操作时间：{_format_order_time(event.operation_time, settings.timezone)}",
            f"操作时间 UTC：{_format_order_time(event.operation_time, 'UTC')}",
            f"原始时间戳（毫秒）：orderUpdateTime={event.order_update_time} / orderTime={event.order_time}",
            f"首次抓取：{observed_at or '未知'}；抓取时记录年龄：{age_text}",
            "杠杆：操作记录未公开",
            f"项目 ID：{settings.portfolio_id}",
            "数据源：币安网页公开最新操作记录（只读）",
        ]
    )


class TelegramNotifier:
    def __init__(self, settings: Settings, *, timeout: float = 20) -> None:
        self.settings = settings
        self.timeout = timeout

    def send_telegram(self, event: TradeEvent, *, observed_at: str | None = None, test: bool = False) -> None:
        url = (
            "https://api.telegram.org/bot"
            f"{self.settings.telegram_bot_token}/sendMessage"
        )
        encoded = urllib.parse.urlencode(
            {
                "chat_id": self.settings.telegram_chat_id,
                "text": ("【测试通知 · 不是真实交易】\n币安监控 Telegram 连通性测试"
                         if test else render_event(event, self.settings, observed_at=observed_at)),
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")
        request = urllib.request.Request(url=url, data=encoded, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not isinstance(result, dict) or result.get("ok") is not True:
            description = (
                result.get("description") if isinstance(result, dict) else "响应无效"
            )
            raise RuntimeError(f"Telegram 发送失败：{description}")

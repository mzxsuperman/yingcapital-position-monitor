from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


DEFAULT_TRADERS_CONFIG_PATH = Path("traders.json")


@dataclass(frozen=True)
class Settings:
    portfolio_id: str
    trader_name: str
    timezone: str
    state_path: Path
    telegram_bot_token: str
    telegram_chat_id: str
    notify_after_ms: int | None = None

    @classmethod
    def all_from_env(
        cls, *, require_notifications: bool = True
    ) -> tuple["Settings", ...]:
        timezone = os.getenv("MONITOR_TIMEZONE", "Asia/Shanghai").strip()
        state_dir = Path(os.getenv("MONITOR_STATE_DIR", ".runtime"))
        config_path = Path(
            os.getenv(
                "TRADERS_CONFIG_PATH", str(DEFAULT_TRADERS_CONFIG_PATH)
            ).strip()
        )
        telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

        try:
            with config_path.open("r", encoding="utf-8") as handle:
                traders = json.load(handle)
        except FileNotFoundError as error:
            raise ValueError(f"交易员配置文件不存在：{config_path}") from error
        except json.JSONDecodeError as error:
            raise ValueError(
                f"交易员配置文件 JSON 格式错误：第 {error.lineno} 行"
            ) from error

        if not isinstance(traders, list):
            raise ValueError("交易员配置文件最外层必须是 JSON 数组")

        settings: list[Settings] = []
        portfolio_ids: set[str] = set()
        for index, trader in enumerate(traders, start=1):
            if not isinstance(trader, dict):
                raise ValueError(f"第 {index} 个交易员必须是 JSON 对象")
            extra_fields = set(trader) - {
                "nickname", "portfolio_id", "enabled", "notify_after"
            }
            if extra_fields:
                raise ValueError(
                    f"第 {index} 个交易员包含不允许的字段："
                    + ", ".join(sorted(extra_fields))
                )

            portfolio_id = trader.get("portfolio_id")
            trader_name = trader.get("nickname")
            enabled = trader.get("enabled")
            if not isinstance(portfolio_id, str):
                raise ValueError(
                    f"第 {index} 个交易员的 portfolio_id 必须使用引号"
                )
            if not isinstance(trader_name, str):
                raise ValueError(f"第 {index} 个交易员的 nickname 必须是文字")
            if not isinstance(enabled, bool):
                raise ValueError(
                    f"第 {index} 个交易员的 enabled 必须是 true 或 false"
                )

            notify_after_ms = None
            if "notify_after" in trader:
                value = trader["notify_after"]
                message = (
                    f"第 {index} 个交易员的 notify_after 必须是带时区的 ISO 8601 时间"
                )
                if not isinstance(value, str):
                    raise ValueError(message)
                try:
                    cutoff = datetime.fromisoformat(value)
                except ValueError as error:
                    raise ValueError(message) from error
                if cutoff.utcoffset() is None:
                    raise ValueError(message)
                notify_after_ms = int(cutoff.timestamp() * 1000)

            portfolio_id = portfolio_id.strip()
            trader_name = trader_name.strip()
            item = cls(
                portfolio_id=portfolio_id,
                trader_name=trader_name,
                timezone=timezone,
                state_path=state_dir / f"{portfolio_id}.json",
                telegram_bot_token=telegram_bot_token,
                telegram_chat_id=telegram_chat_id,
                notify_after_ms=notify_after_ms,
            )
            item.validate(
                require_notifications=require_notifications and enabled
            )
            if portfolio_id in portfolio_ids:
                raise ValueError(f"交易员项目 ID 重复：{portfolio_id}")
            portfolio_ids.add(portfolio_id)
            if enabled:
                settings.append(item)

        return tuple(settings)

    def validate(self, *, require_notifications: bool) -> None:
        if not self.portfolio_id.isdigit():
            raise ValueError("币安项目 ID 必须是数字")
        if not self.trader_name:
            raise ValueError("交易员名称不能为空")
        if not require_notifications:
            return

        missing: list[str] = []
        required = {
            "TELEGRAM_BOT_TOKEN": self.telegram_bot_token,
            "TELEGRAM_CHAT_ID": self.telegram_chat_id,
        }
        for name, value in required.items():
            if not value:
                missing.append(name)
        if missing:
            raise ValueError("缺少通知配置：" + ", ".join(missing))

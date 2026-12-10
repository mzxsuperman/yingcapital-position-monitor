from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .binance import BinanceClient, BinanceError, BinanceOperationsSnapshot, OperationDataUnavailable
from .config import Settings
from .feed import export_feed
from .models import ACTION_LABELS, TradeEvent, parse_orders
from .notify import TelegramNotifier
from .state import PendingNotification, load_state, save_state


LOGGER = logging.getLogger("yingcapital_monitor")
SnapshotLoader = Callable[[Settings], BinanceOperationsSnapshot]


def _now(timezone_name: str) -> str:
    try:
        selected_timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        LOGGER.warning("系统缺少时区 %s，时间回退为 UTC", timezone_name)
        selected_timezone = timezone.utc
    return datetime.now(selected_timezone).isoformat(timespec="milliseconds")


def _deliver_pending(
    state,
    settings: Settings,
    notifier: TelegramNotifier,
) -> list[str]:
    errors: list[str] = []
    if not state.pending:
        return errors
    for item in list(state.pending):
        event_id = item.event.event_id
        if not item.delivered["telegram"]:
            try:
                notifier.send_telegram(item.event, observed_at=item.observed_at)
                item.delivered["telegram"] = True
                save_state(settings.state_path, state)
                LOGGER.info(
                    "[%s] Telegram 已发送：action=%s symbol=%s event=%s",
                    settings.trader_name,
                    ACTION_LABELS[item.event.action],
                    item.event.symbol,
                    event_id[:12],
                )
            except Exception as error:
                errors.append(f"Telegram {event_id}: {type(error).__name__}")
                LOGGER.error(
                    "[%s] Telegram 通知失败，将在下次运行重试："
                    "event=%s（详细错误已隐藏）",
                    settings.trader_name,
                    event_id[:12],
                )

    state.pending = [
        item for item in state.pending if not all(item.delivered.values())
    ]
    save_state(settings.state_path, state)
    return errors


def _merge_seen(old: list[str], current: list[str]) -> list[str]:
    merged: list[str] = []
    known: set[str] = set()
    for fingerprint in old + current:
        if fingerprint not in known:
            known.add(fingerprint)
            merged.append(fingerprint)
    return merged


def run_monitor(settings: Settings, *, collect_only: bool = False, snapshot_loader: SnapshotLoader | None = None) -> int:
    state = load_state(settings.state_path, settings.portfolio_id)
    notifier = TelegramNotifier(settings)
    cutoff = settings.notify_after_ms
    if cutoff is not None:
        state.pending = [
            item for item in state.pending if item.event.operation_time > cutoff
        ]
    delivery_errors = [] if collect_only else _deliver_pending(state, settings, notifier)

    try:
        snapshot = (snapshot_loader(settings) if snapshot_loader is not None else
                    BinanceClient(settings.portfolio_id).fetch_operations())
    except OperationDataUnavailable as error:
        LOGGER.error(
            "[%s] 最新操作记录当前不可用；保留独立状态，不生成提醒：%s",
            settings.trader_name,
            error,
        )
        return 1
    except BinanceError as error:
        LOGGER.error(
            "[%s] 读取最新操作记录失败；保留独立状态，不生成提醒：%s",
            settings.trader_name,
            error,
        )
        return 1

    actual_name = str(snapshot.detail.get("nickname", "")).strip()
    if actual_name and actual_name != settings.trader_name:
        LOGGER.warning(
            "[%s] 配置显示昵称与币安昵称不同：实际=%s；"
            "项目 ID 已验证，继续使用配置昵称监控",
            settings.trader_name,
            actual_name,
        )

    orders = parse_orders(snapshot.order_rows)
    now = _now(settings.timezone)
    if snapshot.order_rows and not orders:
        LOGGER.error("[%s] 操作记录存在但没有可识别的成交；未推进状态", settings.trader_name)
        return 1
    fingerprints = [order.fingerprint for order in orders]
    latest_order = max(
        orders,
        key=lambda order: (order.operation_time, order.order_time),
        default=None,
    )

    if not state.initialized:
        state.initialized = True
        state.initialized_at = now
        state.updated_at = now
        state.last_order_time = latest_order.operation_time if latest_order else None
        state.latest_order_fingerprint = (
            latest_order.fingerprint if latest_order else None
        )
        state.api_index_value = snapshot.index_value
        state.seen_order_fingerprints = _merge_seen([], fingerprints)
        save_state(settings.state_path, state)
        LOGGER.info(
            "[%s] 首次有效运行：已将最新 %d 条操作记录保存为独立基准；"
            "positionShow=%s；不发送旧交易提醒",
            settings.trader_name,
            len(orders),
            snapshot.detail.get("positionShow"),
        )
        return 1 if delivery_errors else 0

    seen = set(state.seen_order_fingerprints)
    unseen_orders = [order for order in orders if order.fingerprint not in seen]
    new_orders = unseen_orders
    if cutoff is not None:
        new_orders = [order for order in unseen_orders if order.operation_time > cutoff]
        skipped = len(unseen_orders) - len(new_orders)
        if skipped:
            LOGGER.info(
                "[%s] 跳过恢复前的 %d 条成交，不发送提醒",
                settings.trader_name,
                skipped,
            )
    new_orders.sort(key=lambda order: (order.operation_time, order.order_time))

    existing_pending = {item.event.event_id for item in state.pending}
    for order in new_orders:
        event = order.to_event()
        if event.event_id not in existing_pending:
            state.pending.append(PendingNotification(event=event, observed_at=now))
            existing_pending.add(event.event_id)

    state.seen_order_fingerprints = _merge_seen(
        state.seen_order_fingerprints, fingerprints
    )
    if unseen_orders or state.api_index_value != snapshot.index_value:
        state.updated_at = now
    state.api_index_value = snapshot.index_value
    if latest_order is not None:
        previous_latest_time = state.last_order_time or 0
        if latest_order.operation_time >= previous_latest_time:
            state.last_order_time = latest_order.operation_time
            state.latest_order_fingerprint = latest_order.fingerprint
    save_state(settings.state_path, state)

    if not new_orders:
        LOGGER.info(
            "[%s] 最新操作记录无新增：读取=%d，接口总数=%d，"
            "positionShow=%s；不发送消息",
            settings.trader_name,
            len(orders),
            snapshot.total,
            snapshot.detail.get("positionShow"),
        )
        return 1 if delivery_errors else 0

    LOGGER.info(
        "[%s] 检测到 %d 条新增真实操作记录，已加入待发队列",
        settings.trader_name,
        len(new_orders),
    )
    new_errors = [] if collect_only else _deliver_pending(state, settings, notifier)
    return 1 if delivery_errors or new_errors else 0


def run_monitors(settings_list: tuple[Settings, ...], *, collect_only: bool = False, snapshot_loader: SnapshotLoader | None = None) -> int:
    failures = 0
    for settings in settings_list:
        try:
            failures += 1 if run_monitor(settings, collect_only=collect_only, snapshot_loader=snapshot_loader) else 0
        except Exception as error:
            failures += 1
            LOGGER.error(
                "[%s] 监控执行失败：%s（不影响其他交易员）",
                settings.trader_name,
                type(error).__name__,
            )
    return 1 if failures else 0


def deliver_monitors(settings_list: tuple[Settings, ...]) -> int:
    failures = 0
    for settings in settings_list:
        try:
            state = load_state(settings.state_path, settings.portfolio_id)
            failures += bool(_deliver_pending(state, settings, TelegramNotifier(settings)))
        except Exception as error:
            LOGGER.error("[%s] 待发队列处理失败：%s", settings.trader_name, type(error).__name__)
            failures += 1
    return int(bool(failures))


def check_api(settings: Settings) -> int:
    try:
        snapshot = BinanceClient(settings.portfolio_id).fetch_operations()
    except OperationDataUnavailable as error:
        LOGGER.error("[%s] 最新操作记录接口不可用：%s", settings.trader_name, error)
        return 2
    except BinanceError as error:
        LOGGER.error("[%s] 币安接口验证失败：%s", settings.trader_name, error)
        return 1

    orders = parse_orders(snapshot.order_rows)
    LOGGER.info(
        "[%s] 接口验证成功：nickname=%s，portfolioType=%s，"
        "positionShow=%s，接口总数=%d，本页有效成交=%d",
        settings.trader_name,
        snapshot.detail.get("nickname"),
        snapshot.detail.get("portfolioType"),
        snapshot.detail.get("positionShow"),
        snapshot.total,
        len(orders),
    )
    if snapshot.order_rows and not orders:
        LOGGER.error("[%s] 操作记录存在但没有可识别的成交", settings.trader_name)
        return 1
    fetched = _now(settings.timezone)
    for latest in sorted(orders, key=lambda order: order.operation_time, reverse=True)[:3]:
        utc = datetime.fromtimestamp(latest.operation_time / 1000, timezone.utc)
        local = utc.astimezone(ZoneInfo(settings.timezone))
        LOGGER.info(
            "[%s] 最新真实记录：action=%s symbol=%s qty=%s price=%s "
            "side=%s positionSide=%s orderTime=%d orderUpdateTime=%d UTC=%s 本地=%s 抓取=%s",
            settings.trader_name,
            ACTION_LABELS[latest.action or ""],
            latest.symbol,
            latest.executed_qty,
            latest.avg_price,
            latest.side,
            latest.position_side,
            latest.order_time,
            latest.order_update_time,
            utc.isoformat(timespec="milliseconds"),
            local.isoformat(timespec="milliseconds"),
            fetched,
        )
    if not orders:
        LOGGER.info("[%s] 当前没有公开操作记录；空列表是有效结果", settings.trader_name)
    return 0


def check_apis(settings_list: tuple[Settings, ...]) -> int:
    results = [check_api(settings) for settings in settings_list]
    return 0 if all(result == 0 for result in results) else 1


def send_test(settings: Settings) -> int:
    now_milliseconds = int(datetime.now(timezone.utc).timestamp() * 1000)
    event = TradeEvent(
        order_fingerprint="telegram-connectivity-test",
        action="OPEN_LONG",
        symbol="TESTUSDT",
        base_asset="TEST",
        quote_asset="USDT",
        side="BUY",
        position_side="LONG",
        order_type="MARKET",
        executed_qty=Decimal("1"),
        avg_price=Decimal("100"),
        total_pnl=Decimal("0"),
        order_time=now_milliseconds,
        order_update_time=now_milliseconds,
    )
    try:
        TelegramNotifier(settings).send_telegram(event, test=True)
        LOGGER.info("Telegram 连通性测试通知已发送")
        return 0
    except Exception:
        LOGGER.error("Telegram 连通性测试失败（详细错误已隐藏）")
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="币安交易员公开操作记录监控")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--check-api",
        action="store_true",
        help="验证所有已启用交易员的最新操作记录接口，不发送通知",
    )
    group.add_argument(
        "--test-notification",
        action="store_true",
        help="仅发送一条 Telegram 连通性测试通知",
    )
    group.add_argument("--collect-only", action="store_true", help="抓取并保存待发状态，不发送通知")
    group.add_argument("--deliver-pending", action="store_true", help="仅发送已持久化的待发记录")
    parser.add_argument("--export-public-feed", type=Path, help="采集并生成公开 JSON，不发送通知；可与 --collect-only 同用")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    if args.export_public_feed and (args.check_api or args.test_notification or args.deliver_pending):
        return 2
    try:
        settings_list = Settings.all_from_env(
            require_notifications=not (args.check_api or args.collect_only or args.export_public_feed)
        )
        if args.check_api:
            return check_apis(settings_list)
        if args.test_notification:
            return send_test(settings_list[0])
        if args.deliver_pending:
            return deliver_monitors(settings_list)
        if args.export_public_feed:
            result, snapshots = export_feed(settings_list, args.export_public_feed)
            if not args.collect_only:
                return result

            def load(settings: Settings) -> BinanceOperationsSnapshot:
                if settings.portfolio_id not in snapshots:
                    raise OperationDataUnavailable("No complete public collection for this portfolio")
                return snapshots[settings.portfolio_id]

            pending_result = run_monitors(settings_list, collect_only=True, snapshot_loader=load)
            return max(result, pending_result)
        return run_monitors(settings_list, collect_only=args.collect_only)
    except Exception as error:
        LOGGER.error("程序执行失败：%s（详细错误已隐藏）", type(error).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())

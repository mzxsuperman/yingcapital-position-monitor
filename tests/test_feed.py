import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yingcapital_monitor.binance import BinanceError, BinanceOperationsSnapshot, MILLISECONDS_PER_DAY
from yingcapital_monitor.config import Settings
from yingcapital_monitor.feed import export_feed


END = 1796875200000
START = END - 7 * MILLISECONDS_PER_DAY
PUBLIC = {"portfolioType": "PUBLIC", "userId": "should-not-publish", "privateLeadPortfolioId": "private-identifier"}


def order(ms):
    return {
        "symbol": "NVDAUSDT", "baseAsset": "NVDA", "quoteAsset": "USDT",
        "side": "BUY", "positionSide": "LONG", "type": "LIMIT", "executedQty": "9521.83",
        "avgPrice": "132.9379696", "orderTime": ms, "orderUpdateTime": ms,
        "accountId": "private-identifier", "totalPnl": "123456.7", "token": "should-not-publish",
    }


def snapshot(rows, detail=PUBLIC):
    return BinanceOperationsSnapshot(detail, rows, len(rows), "internal-cursor")


class PublicFeedTests(unittest.TestCase):
    def test_exports_only_public_fields_with_exact_window_and_order(self):
        with tempfile.TemporaryDirectory() as path:
            output = Path(path) / "public" / "trades.json"
            settings = Settings("1", "熬鹰资本", "America/New_York", Path(path) / "state.json", "secret-token", "secret-chat")
            newest = order(1796740655917)
            fallback = {**order(START + 1), "orderUpdateTime": None}
            rows = [order(START - 1), newest, order(END + 1), order(START), newest, fallback]
            with patch("yingcapital_monitor.feed.time.time_ns", return_value=END * 1_000_000), patch(
                "yingcapital_monitor.feed.BinanceClient.fetch_operations", return_value=snapshot(rows),
            ) as fetch:
                result, collected = export_feed((settings,), output)
            fetch.assert_called_once_with(end_time_ms=END)
            self.assertEqual(result, 0)
            self.assertEqual(set(collected), {"1"})
            body = output.read_text()
            for forbidden in ("accountId", "privateLeadPortfolioId", "userId", "totalPnl", "private-identifier",
                              "should-not-publish", "secret-token", "secret-chat", "internal-cursor"):
                self.assertNotIn(forbidden, body)
            doc = json.loads(body)
            self.assertEqual(doc["collection_status"], "ok")
            self.assertEqual(doc["timezone"], "Asia/Shanghai")
            trader = doc["traders"][0]
            self.assertEqual([r["trade_time_ms"] for r in trader["history_7d"]], [1796740655917, START + 1, START])
            self.assertEqual(trader["latest"], trader["history_7d"][0])
            self.assertEqual(trader["latest"]["trade_time_beijing"], "2026-12-08T22:37:35.917+08:00")
            self.assertEqual(trader["history_7d"][1]["trade_time_field"], "orderTime")
            self.assertIsNone(trader["history_7d"][1]["orderUpdateTime"])

    def test_marks_source_failure_private_portfolio_and_successful_empty_differently(self):
        with tempfile.TemporaryDirectory() as path:
            output = Path(path) / "trades.json"
            settings = tuple(Settings(str(i), str(i), "Asia/Shanghai", Path(path) / str(i), "", "") for i in range(1, 4))
            with patch("yingcapital_monitor.feed.BinanceClient.fetch_operations", side_effect=[
                BinanceError("raw error containing sensitive data"),
                snapshot([order(END)], {"portfolioType": "PRIVATE"}),
                snapshot([]),
            ]):
                result, collected = export_feed(settings, output)
            self.assertEqual(result, 1)
            self.assertEqual(set(collected), {"3"})
            body = output.read_text()
            self.assertNotIn("sensitive data", body)
            doc = json.loads(body)
            self.assertEqual(doc["collection_status"], "partial")
            self.assertEqual([t["history_7d"] for t in doc["traders"]], [None, None, []])
            self.assertEqual([t["collection_status"] for t in doc["traders"]], ["error", "error", "ok"])
            self.assertIsNone(doc["traders"][0]["data_updated_at"])
            self.assertIsNotNone(doc["traders"][2]["data_updated_at"])

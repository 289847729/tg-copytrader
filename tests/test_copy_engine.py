"""跟单逻辑单元测试：python3 -m unittest discover tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import signal_parser  # noqa: E402
from copy_engine import Engine, Params, trader_positions  # noqa: E402

EQ = 500_000.0                     # 带单人账户保证金
F = {"BTCUSDT": {"step": 0.001, "min_qty": 0.001, "min_notional": 50},
     "ETHUSDT": {"step": 0.001, "min_qty": 0.001, "min_notional": 20}}
M = {"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}


def eng():
    return Engine(Params(capital=100, k=0.3, max_total_pct=3.0))


class TestTarget(unittest.TestCase):
    def test_new_open_follows_by_percentage(self):
        e = eng()
        # 他 20 BTC × 5 万 = 100 万，占比 200% → 你 200% × 0.3 × 100 = 60 USDT → 0.0012 BTC
        logs = e.on_state({"BTCUSDT": 20}, EQ, M, M)
        self.assertEqual(e.follow["BTCUSDT"]["status"], "follow")
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], 0.0012)
        self.assertTrue(logs)

    def test_short_is_negative(self):
        e = eng()
        e.on_state({"BTCUSDT": -20}, EQ, M, M)
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], -0.0012)

    def test_add_reduce_close(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, M, M)
        e.on_state({"BTCUSDT": 40}, EQ, M, M)            # 加仓到 400% → 120 USDT
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], 0.0024)
        e.on_state({"BTCUSDT": 30}, EQ, M, M)            # 减 25%
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], 0.0018)
        e.on_state({}, EQ, M, M)                          # 全平
        self.assertEqual(e.follow["BTCUSDT"]["ideal"], 0)
        self.assertEqual(e.follow["BTCUSDT"]["status"], "flat")

    def test_unchanged_qty_no_action(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, M, M)
        self.assertEqual(e.on_state({"BTCUSDT": 20}, EQ, M, M), [])

    def test_total_cap(self):
        e = eng()
        # 他 BTC 占比 800% → 你 240 USDT；ETH 占比 400% → 你 120，但总上限 300 → 只剩 60
        e.on_state({"BTCUSDT": 80}, EQ, M, M)
        e.on_state({"BTCUSDT": 80, "ETHUSDT": 1000}, EQ, M, M)
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"] * 50_000, 240)
        self.assertAlmostEqual(e.follow["ETHUSDT"]["ideal"] * 2_000, 60)

    def test_flip_closes_then_reopens(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, M, M)
        e.on_state({"BTCUSDT": -20}, EQ, M, M)
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], -0.0012)


class TestGates(unittest.TestCase):
    def test_existing_positions_pending_until_decided(self):
        e = eng()
        e.start_pending({"BTCUSDT": 20}, EQ)
        self.assertEqual(e.follow["BTCUSDT"]["status"], "pending")
        e.on_state({"BTCUSDT": 10}, EQ, M, M)            # 他减仓：你没跟，不动
        self.assertEqual(e.follow["BTCUSDT"]["ideal"], 0)
        e.decide("BTCUSDT", "follow", M)                  # 10 BTC = 100% → 30 USDT
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], 0.0006)

    def test_skip_until_trader_flat_then_auto_follow(self):
        e = eng()
        e.start_pending({"BTCUSDT": 20}, EQ)
        e.decide("BTCUSDT", "skip", M)
        e.on_state({"BTCUSDT": 40}, EQ, M, M)
        self.assertEqual(e.follow["BTCUSDT"]["ideal"], 0)
        e.on_state({}, EQ, M, M)
        e.on_state({"BTCUSDT": 20}, EQ, M, M)            # 平仓后重新开：自动跟
        self.assertEqual(e.follow["BTCUSDT"]["status"], "follow")

    def test_slippage_blocks_open(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, {"BTCUSDT": 49_000}, M)  # 偏离 2%
        self.assertEqual(e.follow["BTCUSDT"]["status"], "pending")
        self.assertIn("偏离", e.follow["BTCUSDT"]["note"])

    def test_gate_blocks_open_and_add_but_not_reduce(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, M, M)
        e.on_state({"BTCUSDT": 40}, EQ, M, M, gate="信号已过期")
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], 0.0012)   # 没加
        e.on_state({"BTCUSDT": 20}, EQ, M, M, gate="信号已过期")
        self.assertAlmostEqual(e.follow["BTCUSDT"]["ideal"], 0.0006)   # 按他减的 50% 减
        e.on_state({"ETHUSDT": 100}, EQ, M, M, gate="抓取断档")
        self.assertEqual(e.follow["ETHUSDT"]["status"], "pending")

    def test_no_reference_price_blocks_open(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, {}, M)
        self.assertEqual(e.follow["BTCUSDT"]["status"], "pending")


class TestOrders(unittest.TestCase):
    def test_open_and_tolerance(self):
        e = eng()
        e.on_state({"BTCUSDT": 20}, EQ, M, M)
        o, _ = e.orders({}, F, M)
        self.assertEqual([(x["side"], x["qty"], x["reduce_only"]) for x in o], [("BUY", 0.001, False)])
        o, _ = e.orders({"BTCUSDT": 0.0011}, F, M)        # 差 8% < 10%：不调
        self.assertEqual(o, [])

    def test_below_min_notional_skipped(self):
        e = eng()
        e.on_state({"BTCUSDT": 10}, EQ, M, M)            # 目标 30 USDT < 最小 50
        o, s = e.orders({}, F, M)
        self.assertEqual(o, [])
        self.assertIn("最小下单额", s[0][1])

    def test_close_and_flip(self):
        e = eng()
        e.on_state({"ETHUSDT": 1000}, EQ, M, M)          # 目标 0.06 ETH
        e.on_state({"ETHUSDT": -1000}, EQ, M, M)
        o, _ = e.orders({"ETHUSDT": 0.06}, F, M)
        self.assertEqual([(x["side"], x["qty"], x["reduce_only"]) for x in o],
                         [("SELL", 0.06, True), ("SELL", 0.06, False)])
        e.on_state({}, EQ, M, M)
        o, _ = e.orders({"ETHUSDT": -0.06}, F, M)
        self.assertEqual([(x["side"], x["qty"], x["reduce_only"]) for x in o], [("BUY", 0.06, True)])

    def test_pending_symbol_not_touched(self):
        e = eng()
        e.start_pending({"BTCUSDT": 20}, EQ)
        self.assertEqual(e.orders({}, F, M)[0], [])

    def test_unknown_symbol(self):
        e = eng()
        e.on_state({"XUSDT": 20}, EQ, {"XUSDT": 1}, {"XUSDT": 1})
        o, s = e.orders({}, F, {"XUSDT": 1})
        self.assertEqual(o, [])
        self.assertIn("没有这个合约", s[0][1])


class TestTraderPositions(unittest.TestCase):
    def _p(self, name):
        with open(os.path.join(os.path.dirname(__file__), "..", "samples", name), encoding="utf-8") as f:
            return signal_parser.parse(f.read())

    def test_positions_list(self):
        self.assertEqual(trader_positions(self._p("5_snapshot_new.txt"), {}), {"ANTUSDT": -3634.9})
        self.assertEqual(trader_positions(self._p("4_close.txt"), {"SKHYNIXUSDT": -183.01}), {})

    def test_close_all_template(self):
        """"已全部平仓"模板：没有持仓清单，按动作推出该币种归零，其他币种不动。"""
        p = self._p("6_close_all.txt")
        self.assertEqual((p["kind"], p["action"]["action"], p["action"]["symbol"], p["action"]["side"]),
                         ("action", "close", "NVDAUSDT", "long"))
        self.assertEqual(p["action"]["full_close"], 1)
        self.assertEqual(trader_positions(p, {"NVDAUSDT": 14411.76, "BTCUSDT": -1}), {"BTCUSDT": -1})

    def test_action_only_message(self):
        parsed = {"kind": "action", "has_positions": False, "positions": [],
                  "action": {"symbol": "BTCUSDT", "side": "long", "new_qty": 0.0, "full_close": 1}}
        self.assertEqual(trader_positions(parsed, {"BTCUSDT": 14.84, "ETHUSDT": 1}), {"ETHUSDT": 1})

    def test_both_sides_same_symbol_rejected(self):
        parsed = {"kind": "snapshot", "has_positions": True, "positions": [
            {"symbol": "BTCUSDT", "side": "long", "qty": 1}, {"symbol": "BTCUSDT", "side": "short", "qty": 1}]}
        self.assertIsNone(trader_positions(parsed, {}))


if __name__ == "__main__":
    unittest.main()

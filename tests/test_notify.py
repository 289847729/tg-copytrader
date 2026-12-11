"""弹框提醒单元测试：只测合并与待决定检测，不会真的弹框。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import notify  # noqa: E402
from copy_engine import Engine, Params  # noqa: E402

EQ = 500_000.0
M = {"BTCUSDT": 50_000.0, "ETHUSDT": 2_000.0}


class TestMerge(unittest.TestCase):
    def test_same_title_dedup_lines(self):
        t, b = notify.merge([("A", "x\ny"), ("A", "y\nz")])
        self.assertEqual((t, b), ("A", "x\ny\nz"))

    def test_different_titles(self):
        t, _ = notify.merge([("A", "x"), ("B", "y")])
        self.assertIn("多项", t)

    def test_truncates_long_list(self):
        _, b = notify.merge([("A", "\n".join(f"line{i}" for i in range(20)))], max_lines=8)
        self.assertEqual(len(b.split("\n")), 9)
        self.assertIn("另有 12 条", b.split("\n")[-1])

    def test_script_has_no_user_text(self):
        """脚本只通过 argv 取内容；弹框文字里带引号也不会被当成脚本。"""
        self.assertTrue(all("BTC" not in l and "\\" not in l for l in notify.SCRIPT))


class TestPendingSymbols(unittest.TestCase):
    def test_pending_listed_and_cleared(self):
        e = Engine(Params(capital=100))
        e.start_pending({"BTCUSDT": 20}, EQ)
        self.assertEqual(list(e.pending_symbols()), ["BTCUSDT"])
        e.decide("BTCUSDT", "skip", M)
        self.assertEqual(e.pending_symbols(), {})

    def test_gate_makes_pending(self):
        e = Engine(Params(capital=100))
        e.on_state({"ETHUSDT": 100}, EQ, M, M, gate="信号已过期 300 秒")
        self.assertIn("ETHUSDT", e.pending_symbols())

    def test_trader_closed_not_pending(self):
        e = Engine(Params(capital=100))
        e.start_pending({"BTCUSDT": 20}, EQ)
        e.on_state({}, EQ, M, M)  # 他平仓
        self.assertEqual(e.pending_symbols(), {})


if __name__ == "__main__":
    unittest.main()

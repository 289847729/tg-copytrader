"""用数据库里的历史消息回放跟单逻辑，打印每一步会下的单和最终模拟盈亏。不联网下单，不改数据库。

    python3 replay.py                 # 默认参数（资金、k、T 取自 .env）
    python3 replay.py --capital 100 --k 0.3 --total 3

价格用消息里自带的价格（成交均价 / 标记价 / 由浮盈反推），所以滑点检查总是通过；
信号过期、抓取断档、当日亏损这些实时风控在回放里不生效。交易规则取币安当前的。
"""
import argparse

import binance
import config
import db
import signal_parser
from copy_engine import Engine, Params, message_entries, message_prices, trader_positions
from trader import Sim


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, default=config.CAPITAL)
    ap.add_argument("--k", type=float, default=config.COPY_K)
    ap.add_argument("--total", type=float, default=config.COPY_MAX_TOTAL)
    ap.add_argument("--quiet", action="store_true", help="只打印订单和汇总")
    args = ap.parse_args()

    conn = db.connect(config.DB_PATH)
    rows = conn.execute("SELECT msg_id, sent_at, text FROM raw_messages ORDER BY msg_id").fetchall()
    filters = binance.from_env("live").filters()
    p = Params(capital=args.capital, k=args.k, max_total_pct=args.total, max_slippage=config.MAX_SLIPPAGE)
    e, sim, marks = Engine(p), Sim(), {}
    n_orders, peak_pct = 0, 0.0

    print(f"回放 {len(rows)} 条消息，资金 {p.capital} USDT，k={p.k}，总上限 {p.max_total_pct:.0%}\n")
    for msg_id, sent_at, text in rows:
        parsed = signal_parser.parse(text)
        if parsed["kind"] == "unparsed":
            print(f"#{msg_id} ⚠ 无法解析，跳过")
            continue
        state = trader_positions(parsed, e.trader)
        if state is None:
            continue
        refs = message_prices(parsed)
        marks.update(refs)
        logs = e.on_state(state, parsed["account"].get("margin_total"), refs, marks,
                          entries=message_entries(parsed))
        if not args.quiet:
            for sym, note in logs:
                print(f"#{msg_id} {sent_at[5:16]} {sym}: {note}")
        orders, skipped = e.orders(sim.positions(), filters, marks)
        for o in orders:
            sim.fill(o["symbol"], o["qty"] if o["side"] == "BUY" else -o["qty"], o["price"])
            n_orders += 1
            print(f"#{msg_id} {sent_at[5:16]}   → {o['reason']} {o['side']} {o['qty']:.6g} {o['symbol']} "
                  f"@ {o['price']:.6g}（{o['qty'] * o['price']:.2f} USDT）{' reduceOnly' if o['reduce_only'] else ''}")
        if not args.quiet:
            for sym, why in skipped:
                print(f"#{msg_id}   · {sym} 跳过：{why}")
        held = sum(abs(q) * marks.get(s, 0) for s, q in sim.positions().items())
        peak_pct = max(peak_pct, held / p.capital)

    eq = sim.equity(p.capital, marks)
    print(f"\n订单 {n_orders} 笔；最高总占比 {peak_pct:.0%}；仍持有 {sim.positions() or '无'}")
    print(f"已实现 {sim.realized:+.2f}，手续费 -{sim.fees:.2f}，期末权益 {eq:.2f} USDT（{eq / p.capital - 1:+.2%}）")
    print("说明：成交价取消息里的价格，实际会有 15–40 秒延迟和滑点，结果只用来检查逻辑，不代表收益。")


if __name__ == "__main__":
    main()

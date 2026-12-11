"""跟单主循环：读取数据库里的新消息 → 推出带单人持仓 → 计算你的目标仓位 → 风控 → 下单或模拟。

    python3 trader.py            # 单独运行（默认干跑）；一般由 server.py 在后台线程里启动

模式由 .env 的 TRADE_MODE 决定：dry 干跑（模拟成交，不需要 API Key）/ testnet 测试网 / live 实盘。
每个模式的跟单状态分开保存，切换模式后所有已有仓位重新进入"待你决定"，不会自动追单。
"""
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import binance
import config
import db
import notify as notify_mod
import signal_parser
from copy_engine import Engine, Params, message_entries, message_prices, sign, trader_positions

log = logging.getLogger("trader")
BJ = timezone(timedelta(hours=8))
FEE = 0.0005  # 市价单手续费率（模拟用）


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Sim:
    """干跑用的模拟账户：按标记价成交，扣手续费。"""

    def __init__(self, data=None):
        data = data or {}
        self.pos = data.get("pos", {})  # symbol -> {qty(带符号), entry}
        self.realized = data.get("realized", 0.0)
        self.fees = data.get("fees", 0.0)

    def dump(self):
        return {"pos": self.pos, "realized": self.realized, "fees": self.fees}

    def positions(self):
        return {s: p["qty"] for s, p in self.pos.items() if p["qty"]}

    def fill(self, sym, signed_qty, price):
        p = self.pos.setdefault(sym, {"qty": 0.0, "entry": 0.0})
        self.fees += abs(signed_qty) * price * FEE
        q0, q1 = p["qty"], p["qty"] + signed_qty
        if q0 == 0 or sign(q0) == sign(signed_qty):
            p["entry"] = (abs(q0) * p["entry"] + abs(signed_qty) * price) / abs(q1)
        else:
            closed = min(abs(signed_qty), abs(q0))
            self.realized += closed * (price - p["entry"]) * sign(q0)
            if sign(q1) != sign(q0) and q1:
                p["entry"] = price
        p["qty"] = round(q1, 12)
        if not p["qty"]:
            del self.pos[sym]

    def equity(self, capital, marks):
        upnl = sum(p["qty"] * (marks.get(s, p["entry"]) - p["entry"]) for s, p in self.pos.items())
        return capital + self.realized - self.fees + upnl


class Trader:
    def __init__(self, conn, mode=None):
        self.conn = conn
        self.mode = mode or config.TRADE_MODE
        if self.mode not in ("dry", "testnet", "live"):
            raise SystemExit(f"TRADE_MODE 只能是 dry / testnet / live，当前为 {self.mode}")
        self.params = Params(capital=config.CAPITAL, k=config.COPY_K, max_total_pct=config.COPY_MAX_TOTAL,
                             max_slippage=config.MAX_SLIPPAGE)
        # 价格和交易规则始终取实盘公开接口（测试网价格和实盘不同，信号来自实盘）
        self.public = binance.from_env("live")
        self.client = binance.from_env(self.mode) if self.mode != "dry" else None
        self.sim = Sim(db.get_meta(conn, "sim"))
        self.filters, self.filters_at = {}, 0
        self.marks, self.marks_at = {}, 0
        self.equity_cache = (None, 0)
        self.cooldown = {}       # symbol -> 在此时间前不再下单（下单后等仓位刷新、失败后退避）
        self.last_skip = {}      # symbol -> 上次记录的跳过原因（去重）
        self.notified = set(db.get_meta(conn, self.key("notified"), []))  # 已弹框提醒过的待决定币种
        self.stopped = None
        self.hedge = False
        self.engine = Engine(self.params, db.get_meta(conn, self.key("engine")))
        if self.client:
            self.hedge = self.client.hedge_mode()
            log.info("币安账户持仓模式：%s", "双向" if self.hedge else "单向")
        if db.get_meta(conn, self.key("cursor")) is None:
            self._first_start()

    def key(self, name):
        return f"copy:{self.mode}:{name}"

    # ---------- 记录 ----------
    def event(self, kind, message, symbol=None, msg_id=None, order=None, notify=None):
        """记录一条跟单日志。告警和失败默认会弹框提醒；notify=False 可关闭（如你自己触发的急停）。"""
        o = order or {}
        if notify is None:
            notify = kind in ("alert", "failed")
        if notify:
            who = " ".join(x for x in (f"#{msg_id}" if msg_id else "", symbol or "") if x)
            title = "熬鹰跟单：下单失败" if kind == "failed" else "熬鹰跟单：消息需要你确认"
            notify_mod.send(title, f"{who + '：' if who else ''}{message}")
        with self.conn:
            self.conn.execute(
                "INSERT INTO copy_events(ts, mode, msg_id, symbol, kind, side, qty, price, reduce_only, message) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (now_iso(), self.mode, msg_id, symbol, kind, o.get("side"), o.get("qty"), o.get("price"),
                 int(o["reduce_only"]) if o else None, message))
        log.log(logging.WARNING if kind in ("alert", "failed") else logging.INFO, "[%s] %s %s", kind,
                symbol or "", message)

    def save(self):
        db.set_meta(self.conn, self.key("engine"), self.engine.dump())
        if self.mode == "dry":
            db.set_meta(self.conn, "sim", self.sim.dump())

    # ---------- 行情 ----------
    def refresh_market(self):
        t = time.time()
        if t - self.filters_at > 3600:
            self.filters, self.filters_at = self.public.filters(), t
        if t - self.marks_at > 3:
            self.marks, self.marks_at = self.public.marks(), t

    def my_equity(self):
        if self.mode == "dry":
            return self.sim.equity(self.params.capital, self.marks)
        v, at = self.equity_cache
        if time.time() - at > 30:
            v = self.client.equity()
            self.equity_cache = (v, time.time())
        return v

    def actual(self):
        return self.sim.positions() if self.mode == "dry" else self.client.positions()

    # ---------- 启动 ----------
    def _first_start(self):
        """首次以某模式启动：用全部历史推出他当前的持仓，全部进入"待你决定"。"""
        rows = self.conn.execute("SELECT msg_id, text FROM raw_messages ORDER BY msg_id").fetchall()
        state, equity, entries = {}, None, {}
        for _, text in rows:
            parsed = signal_parser.parse(text)
            s = trader_positions(parsed, state)
            if s is None:
                continue
            state = s
            equity = parsed["account"].get("margin_total") or equity
            if parsed.get("has_positions"):
                entries = message_entries(parsed)
        self.engine.start_pending(state, equity, entries)
        cursor = self.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
        db.set_meta(self.conn, self.key("cursor"), cursor)
        db.set_meta(self.conn, self.key("last_msg"), rows[-1][0] if rows else 0)
        self.save()
        self.event("info", f"首次启动（{self.mode}），他当前持有 {len(state)} 个仓位："
                   + ("、".join(state) or "无") + "，均等你决定")

    # ---------- 风控 ----------
    def gate(self, sent_at):
        """返回不允许开仓/加仓的原因；None 表示放行。减仓/平仓不受此限制。"""
        if sent_at:
            age = time.time() - datetime.fromisoformat(sent_at).timestamp()
            if age > config.SIGNAL_MAX_AGE:
                return f"信号已过期 {age:.0f} 秒"
        ok = db.get_meta(self.conn, "last_fetch_ok")
        if not ok or time.time() - ok > config.FEED_MAX_GAP:
            return "抓取断档"
        loss = self.daily_loss()
        if loss is not None and loss > config.DAILY_LOSS:
            return f"当日亏损 {loss:.1%} 超过上限"
        return None

    def daily_loss(self):
        eq = self.my_equity()
        if eq is None:
            return None
        today = datetime.now(BJ).date().isoformat()
        start = db.get_meta(self.conn, self.key("day_start"))
        if not start or start["date"] != today:
            start = {"date": today, "equity": eq}
            db.set_meta(self.conn, self.key("day_start"), start)
        return max(0.0, (start["equity"] - eq) / start["equity"]) if start["equity"] else None

    # ---------- 主流程 ----------
    def step(self):
        self.refresh_market()
        self.apply_decisions()
        self.process_messages()
        self.notify_pending()
        self.execute()
        self.save()
        self.publish()

    def notify_pending(self):
        """有币种新进入"待你决定"时弹框。已提醒过的记在数据库里，重启后不会重复弹；
        币种离开待决定状态（你做了选择，或他平仓）后，下次再进入会重新提醒。"""
        pending = self.engine.pending_symbols()
        new = sorted(set(pending) - self.notified)
        for sym in new:
            r = pending[sym]
            side = "多" if r["trader_qty"] > 0 else "空"
            entry = f"，他的均价 {r['entry']:g}" if r.get("entry") else ""
            mark = f"，现价 {self.marks[sym]:g}" if self.marks.get(sym) else ""
            notify_mod.send("熬鹰跟单：需要你决定是否跟单",
                            f"{sym}（{side}）{entry}{mark}\n{r['note'] or '待你决定'}")
        if set(pending) != self.notified:
            self.notified = set(pending)
            db.set_meta(self.conn, self.key("notified"), sorted(self.notified))

    def apply_decisions(self):
        rows = self.conn.execute("SELECT id, symbol, decision FROM copy_decisions WHERE done=0 ORDER BY id").fetchall()
        for i, sym, decision in rows:
            self.event("info", "你的决定：" + self.engine.decide(sym, decision, self.marks), sym)
            with self.conn:
                self.conn.execute("UPDATE copy_decisions SET done=1 WHERE id=?", (i,))

    def process_messages(self):
        cursor = db.get_meta(self.conn, self.key("cursor"), 0)
        last_msg = db.get_meta(self.conn, self.key("last_msg"), 0)
        rows = self.conn.execute(
            "SELECT e.seq, r.msg_id, r.sent_at, r.text FROM events e JOIN raw_messages r "
            "ON r.chat_id=e.chat_id AND r.msg_id=e.msg_id WHERE e.seq > ? ORDER BY e.seq", (cursor,)).fetchall()
        for seq, msg_id, sent_at, text in rows:
            cursor = seq
            if msg_id < last_msg:
                continue  # 更早消息被编辑：他的持仓以最新消息为准
            last_msg = msg_id
            parsed = signal_parser.parse(text)
            if parsed["kind"] == "unparsed":
                self.event("alert", "带频道标识的消息无法解析，本条不跟，请检查原文", msg_id=msg_id)
                continue
            state = trader_positions(parsed, self.engine.trader)
            if state is None:
                if parsed["kind"] in ("action", "snapshot"):
                    self.event("alert", "无法从本条推出完整持仓（缺字段或同币种多空并存），本条不跟", msg_id=msg_id)
                continue
            for sym, note in self.engine.on_state(
                    state, parsed["account"].get("margin_total"), message_prices(parsed), self.marks,
                    gate=self.gate(sent_at), entries=message_entries(parsed)):
                self.event("info", note, sym, msg_id)
        db.set_meta(self.conn, self.key("cursor"), cursor)
        db.set_meta(self.conn, self.key("last_msg"), last_msg)

    def execute(self):
        stopped, before = os.path.exists(config.STOP_FILE), self.stopped
        if stopped != before:
            self.stopped = stopped
            if stopped:
                self.event("alert", f"检测到 {config.STOP_FILE} 文件，急停：停止一切下单（不平仓）", notify=False)
            elif before is not None:
                self.event("info", "急停已解除")
        self.last_actual = self.actual()
        if stopped:
            return
        orders, skipped = self.engine.orders(self.last_actual, self.filters, self.marks)
        for sym, why in skipped:
            if self.last_skip.get(sym) != why:
                self.last_skip[sym] = why
                self.event("skip", why, sym)
        for o in orders:
            sym = o["symbol"]
            if time.time() < self.cooldown.get(sym, 0):
                continue
            self.last_skip.pop(sym, None)
            signed_qty = o["qty"] if o["side"] == "BUY" else -o["qty"]
            if self.mode == "dry":
                self.sim.fill(sym, signed_qty, o["price"])
                self.event("order", f"[模拟] {o['reason']}", sym, order=o)
                continue
            try:
                if not o["reduce_only"]:
                    self.client.prepare(sym, config.LEVERAGE)
                r = self.client.market_order(sym, o["side"], o["qty"], o["reduce_only"], self.hedge)
                o["price"] = float(r.get("avgPrice") or o["price"] or 0)
                self.event("order", f"{o['reason']}，订单号 {r.get('orderId')}，状态 {r.get('status')}", sym, order=o)
                self.cooldown[sym] = time.time() + 5
            except Exception as e:
                self.event("failed", f"{o['reason']}失败：{e}", sym, order=o)
                self.cooldown[sym] = time.time() + 60
            if not o["reduce_only"]:
                break  # 开仓/加仓每轮最多一笔，下一轮按最新仓位再算

    def publish(self):
        """给网页用的状态快照。"""
        actual = self.sim.positions() if self.mode == "dry" else getattr(self, "last_actual", {})
        eq_trader = self.engine.equity
        rows = []
        for sym, r in sorted(self.engine.follow.items()):
            have = (actual or {}).get(sym, 0.0)
            if not (r["trader_qty"] or r["ideal"] or have or r["status"] == "pending"):
                continue
            mark = self.marks.get(sym)
            rows.append({**r, "symbol": sym, "mark": mark, "actual": have,
                         "trader_pct": abs(r["trader_qty"]) * mark / eq_trader if mark and eq_trader else None,
                         "ideal_notional": abs(r["ideal"]) * mark if mark else None,
                         "actual_notional": abs(have) * mark if mark else None,
                         "my_pct_if_follow": (abs(r["trader_qty"]) * mark / eq_trader * self.params.k)
                         if mark and eq_trader else None})
        eq = self.my_equity()
        start = db.get_meta(self.conn, self.key("day_start"))
        db.set_meta(self.conn, "copy_state", {
            "mode": self.mode, "updated": time.time(), "stopped": bool(self.stopped), "hedge": self.hedge,
            "params": {"capital": self.params.capital, "k": self.params.k, "max_total": self.params.max_total_pct,
                       "leverage": config.LEVERAGE, "slippage": self.params.max_slippage,
                       "max_age": config.SIGNAL_MAX_AGE, "daily_loss": config.DAILY_LOSS},
            "gate": self.gate(None), "equity": eq, "day_start": start and start["equity"],
            "trader_equity": eq_trader, "rows": rows})


def run_forever(conn_path=None, interval=2):
    conn = db.connect(conn_path or config.DB_PATH)
    trader = None
    while True:
        try:
            trader = trader or Trader(conn)
            trader.step()
        except SystemExit:
            raise
        except Exception as e:
            log.exception("跟单循环出错：%s", e)
            db.set_meta(conn, "copy_state", {"mode": config.TRADE_MODE, "updated": time.time(), "error": str(e)})
            time.sleep(10)
        time.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_forever()

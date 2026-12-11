"""跟单核心逻辑：纯计算，不联网、不读写数据库，便于单元测试和历史回放。

规则（按仓位百分比跟单）：
- 带单人某币种占比 = |持仓量| × 价格 ÷ 他的账户保证金；你的目标名义价值 = 占比 × k × 你的资金，
  所有持仓合计不超过 T × 你的资金，超出就缩小。
- 新开仓：满足条件就自动跟；不满足（信号过期、滑点过大、抓取断档、当日亏损超限、无参考价）
  或启动时他已持有的仓位，进入"待你决定"。
- 加仓：目标取 max(当前目标, 按占比重算的目标)；不满足条件就不加，只记录原因。
- 减仓：按他减仓的同等比例减（不受任何限制，保证能退出）。
- 他平仓或翻向：先全平；翻向后的新方向按新开仓处理。
"""
import math
from dataclasses import dataclass


@dataclass
class Params:
    capital: float = 100.0       # 你的资金（USDT）
    k: float = 0.3               # 缩放系数：你的占比 = 他的占比 × k
    max_total_pct: float = 3.0   # 总占比上限 T（300%）
    max_slippage: float = 0.005  # 当前价偏离他成交价超过 0.5% 不追
    min_rebalance: float = 0.10  # 目标与实际相差不到 10% 不调整


def sign(x):
    return (x > 0) - (x < 0)


def trader_positions(parsed, prev):
    """从一条已解析消息推出带单人的完整持仓 {symbol: 带符号数量(多正空负)}，推不出返回 None。"""
    if parsed.get("kind") not in ("action", "snapshot"):
        return None
    if parsed.get("has_positions"):
        state = {}
        for p in parsed["positions"]:
            if p.get("qty") is None or p.get("side") not in ("long", "short") or p["symbol"] in state:
                return None  # 缺数量/方向，或同币种同时多空：不猜
            if p["qty"]:
                state[p["symbol"]] = p["qty"] if p["side"] == "long" else -p["qty"]
        return state
    a = parsed.get("action")
    if not a:
        return None
    q = 0.0 if a.get("full_close") else a.get("new_qty")
    if q is None:
        return None
    state = dict(prev or {})
    state.pop(a["symbol"], None)
    if q:
        state[a["symbol"]] = q if a["side"] == "long" else -q
    return state


def message_prices(parsed):
    """消息里各币种在发出时刻的价格：优先本次成交均价，其次标记价/当前价，再次由均价和浮盈反推。"""
    refs = {}
    for p in parsed.get("positions", []):
        px = p.get("mark_price") or p.get("last_price")
        if not px and p.get("entry_price") and p.get("upnl") is not None and p.get("qty"):
            d = p["upnl"] / p["qty"]
            px = p["entry_price"] + (d if p.get("side") == "long" else -d)
        if px and px > 0:
            refs[p["symbol"]] = px
    a = parsed.get("action")
    if a:
        if a.get("fill_price"):
            refs[a["symbol"]] = a["fill_price"]
        elif a.get("mark_price"):
            refs.setdefault(a["symbol"], a["mark_price"])
    return refs


def message_entries(parsed):
    """消息里各持仓的均价（用于"待你决定"卡片展示）。"""
    return {p["symbol"]: p.get("entry_price") for p in parsed.get("positions", [])}


def floor_step(x, step):
    if not step:
        return x
    return round(math.floor(x / step + 1e-9) * step, 12)


class Engine:
    def __init__(self, params, data=None):
        self.p = params
        data = data or {}
        self.follow = data.get("follow", {})  # symbol -> {status, trader_qty, ideal, entry, note}
        self.trader = data.get("trader", {})  # 带单人最新持仓 {symbol: 带符号数量}
        self.equity = data.get("equity")      # 带单人最新账户保证金

    def dump(self):
        return {"follow": self.follow, "trader": self.trader, "equity": self.equity}

    # ---------- 目标仓位 ----------
    def target_qty(self, sym, trader_qty, marks):
        """返回 (你的目标数量(绝对值), 说明)。"""
        mark = marks.get(sym)
        if not mark or not self.equity:
            return 0.0, "缺少价格或带单人账户保证金"
        notional = abs(trader_qty) * mark / self.equity * self.p.k * self.p.capital
        other = sum(abs(r["ideal"]) * marks.get(s, 0) for s, r in self.follow.items() if s != sym)
        room = max(0.0, self.p.max_total_pct * self.p.capital - other)
        note = ""
        if notional > room:
            note = f"触及总占比上限，{notional:.2f}→{room:.2f} USDT"
            notional = room
        return notional / mark, note

    def _rec(self, sym):
        return self.follow.setdefault(sym, {"status": "flat", "trader_qty": 0.0, "ideal": 0.0,
                                            "entry": None, "note": ""})

    def _increase_block(self, sym, gate, refs, marks):
        if gate:
            return gate
        ref, mark = refs.get(sym), marks.get(sym)
        if not ref or not mark:
            return "无参考价"
        dev = abs(mark - ref) / ref
        if dev > self.p.max_slippage:
            return f"当前价偏离他的成交价 {dev:.2%}"
        return None

    # ---------- 状态推进 ----------
    def start_pending(self, state, equity=None, entries=None):
        """首次启动：他已持有的仓位全部进入"待你决定"。"""
        entries = entries or {}
        self.trader = dict(state)
        if equity:
            self.equity = equity
        for sym, q in state.items():
            r = self._rec(sym)
            r.update(status="pending", trader_qty=q, ideal=0.0, entry=entries.get(sym),
                     note="启动时他已持有，等你决定")

    def on_state(self, state, equity, refs, marks, gate=None, entries=None):
        """带单人持仓更新。gate 非空表示本条信号不允许开仓/加仓（值为原因）。返回 [(symbol, 说明)]。"""
        if equity:
            self.equity = equity
        entries = entries or {}
        logs = []
        for sym in sorted(set(state) | {s for s, r in self.follow.items() if r["trader_qty"]}):
            q, r = state.get(sym, 0.0), self._rec(sym)
            q0 = r["trader_qty"]
            if entries.get(sym):
                r["entry"] = entries[sym]
            if q == q0:
                continue
            r["trader_qty"] = q

            if q0 and (q == 0 or sign(q) != sign(q0)):  # 平仓或翻向：先全平
                if r["status"] == "follow" and r["ideal"]:
                    logs.append((sym, "他已平仓，跟随全平" if q == 0 else "他翻向，先全平"))
                r.update(status="flat", ideal=0.0, note="")
                q0 = 0.0
                if q == 0:
                    continue

            if q0 == 0:  # 新开仓
                block = self._increase_block(sym, gate, refs, marks)
                if block:
                    r.update(status="pending", ideal=0.0, note=f"新开仓未自动跟：{block}，等你决定")
                    logs.append((sym, r["note"]))
                else:
                    t, note = self.target_qty(sym, q, marks)
                    if t <= 0:
                        r.update(status="pending", ideal=0.0, note=f"新开仓未自动跟：{note}，等你决定")
                        logs.append((sym, r["note"]))
                    else:
                        r.update(status="follow", ideal=sign(q) * t, note=note)
                        logs.append((sym, f"他新开仓，跟随，目标 {sign(q) * t:.6g}" + (f"（{note}）" if note else "")))
            elif r["status"] != "follow":
                continue  # 待决定/不跟的币种：只记录他的数量
            elif abs(q) < abs(q0):  # 减仓：同比例
                r["ideal"] *= abs(q) / abs(q0)
                logs.append((sym, f"他减仓 {1 - abs(q) / abs(q0):.1%}，同比例减，目标 {r['ideal']:.6g}"))
            else:  # 加仓
                block = self._increase_block(sym, gate, refs, marks)
                if block:
                    logs.append((sym, f"他加仓，未跟：{block}"))
                    continue
                t, note = self.target_qty(sym, q, marks)
                if t > abs(r["ideal"]):
                    r["ideal"] = sign(q) * t
                r["note"] = note
                logs.append((sym, f"他加仓，目标 {r['ideal']:.6g}" + (f"（{note}）" if note else "")))
        self.trader = dict(state)
        return logs

    def decide(self, sym, decision, marks):
        """你对"待你决定"的币种做选择：follow 按现价跟上 / skip 这一轮不跟。"""
        r = self.follow.get(sym)
        if not r or r["status"] != "pending" or not r["trader_qty"]:
            return f"{sym} 当前不需要决定"
        if decision == "skip":
            r.update(status="skip", note="你选择这一轮不跟，等他平仓后重新开仓再跟")
            return f"{sym} 这一轮不跟"
        t, note = self.target_qty(sym, r["trader_qty"], marks)
        if t <= 0:
            return f"{sym} 无法计算目标：{note}"
        r.update(status="follow", ideal=sign(r["trader_qty"]) * t, note=note)
        return f"{sym} 按现价跟上，目标 {r['ideal']:.6g}" + (f"（{note}）" if note else "")

    def pending_symbols(self):
        """当前"待你决定"且他仍持有的币种 {symbol: 记录}，用于弹框提醒。"""
        return {s: r for s, r in self.follow.items() if r["status"] == "pending" and r["trader_qty"]}

    # ---------- 生成订单 ----------
    def orders(self, actual, filters, marks):
        """对比目标与实际持仓，返回订单列表和跳过原因。actual/目标均为带符号数量。

        只管理处于 follow 或 flat 状态的币种；pending/skip 的币种不动。
        """
        out, skipped = [], []
        for sym, r in self.follow.items():
            if r["status"] not in ("follow", "flat"):
                continue
            want, have = (r["ideal"] if r["status"] == "follow" else 0.0), actual.get(sym, 0.0)
            f, mark = filters.get(sym), marks.get(sym)
            if not f:
                if want or have:
                    skipped.append((sym, "币安没有这个合约"))
                continue
            if have and (want == 0 or sign(want) != sign(have)):  # 全平（翻向时先平）
                out.append(self._order(sym, -have, True, mark, "全平"))
                have = 0.0
                if want == 0:
                    continue
            diff = want - have
            if not diff or (want and abs(diff) < self.p.min_rebalance * abs(want)):
                continue
            reduce_only = abs(want) < abs(have)
            qty = floor_step(abs(diff), f["step"])
            if qty < f["min_qty"] or (not reduce_only and (not mark or qty * mark < f["min_notional"])):
                skipped.append((sym, f"差额 {abs(diff):.6g} 低于最小下单额"))
                continue
            out.append(self._order(sym, sign(diff) * qty, reduce_only, mark,
                                   "减仓" if reduce_only else ("开仓" if not have else "加仓")))
        return out, skipped

    @staticmethod
    def _order(sym, signed_qty, reduce_only, mark, reason):
        return {"symbol": sym, "side": "BUY" if signed_qty > 0 else "SELL", "qty": abs(signed_qty),
                "reduce_only": reduce_only, "price": mark, "reason": reason}

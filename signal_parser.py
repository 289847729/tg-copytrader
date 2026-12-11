"""熬鹰币安实盘消息解析：原文 -> 结构化 dict。纯函数，不依赖 Telegram。"""
import re

TAG = "熬鹰币安实盘"

ACTIONS = {"开仓": "open", "加仓": "add", "减仓": "reduce", "平仓": "close",
           "持仓增加": "add", "持仓减少": "reduce"}
SIDES = {"做多": "long", "做空": "short", "平多": "long", "平空": "short", "多": "long", "空": "short"}
MARGIN_MODES = {"全仓": "cross", "逐仓": "isolated"}

SYM = r"[^\s·|【】：:]+"  # 币种名可能是中文，如 牛来USDT
# 📈 加仓 · ETHUSDT 永续 · 做多 / ⚪ 持仓增加 · BTCUSDT · 成交笔数待确认 / 📈 注意，平仓 / 已全部平仓
HEADER_RE = re.compile(
    rf"^[^\w\n]*(?:注意，|已全部)?(开仓|加仓|减仓|平仓|持仓增加|持仓减少)(?=\s*·|\s*$)"
    rf"(?:\s*·\s*({SYM})\s*(?:永续)?(?:\s*·\s*(做多|做空|平多|平空))?)?", re.M
)
# 1. 币种：1000PEPEUSDT 永续 | 全仓 | 10x
POS_FULL_RE = re.compile(rf"^\d+\.\s*币种[：:]\s*({SYM})\s*(?:永续)?\s*\|\s*(\S+)\s*\|\s*(\d+)x")
# 兼容两种写法：ETHUSDT · 多 / ANTUSDT 永续 · 做空 · 全仓
POS_SHORT_RE = re.compile(rf"^({SYM})\s*(?:永续)?\s*·\s*(做多|做空|多|空)(?:\s*·\s*(全仓|逐仓))?\s*$")
# 旧模板动作区：【币种】 BTCUSDT 永续 | 全仓
COIN_RE = re.compile(rf"^({SYM})\s*(?:永续)?\s*(?:\|\s*(全仓|逐仓))?")
# 消息带有完整的"当前持仓"清单（没列出的币种即为 0 仓位）
HAS_POSITIONS_RE = re.compile(r"全部持仓|当前持仓\s*·|当前无持仓")
# 【字段】：值 / 【字段】 值，同一行可能有多个，以 · 或 → 分隔
KV_RE = re.compile(r"【([^】]+)】[：:]?\s*([^【\n]*)")
# 行首时间（事件时间），【持仓快照】行内的时间不算
TIME_RE = re.compile(r"^(\d{4})/(\d{2})/(\d{2}) (\d{2}:\d{2}:\d{2})", re.M)
# 数字：支持 -18,091.05 / +10,372.62 / 0.0{2}37137043（小数部分最后一位重复 n 次）
NUM_RE = re.compile(r"([+-]?)(\d[\d,]*)(?:\.(\d*)(?:\{(\d+)\}(\d+))?)?")
PCT_RE = re.compile(r"([+-]?\d[\d,]*(?:\.\d+)?)\s*%")

ACCOUNT_KEYS = {
    "持仓数量": "position_count",
    "总保证金": "margin_total",
    "账户保证金": "margin_total",
    "总浮动收益": "upnl_total",
    "总已实现盈亏": "realized_total",
}
POSITION_KEYS = {
    "持仓量": "qty",
    "开仓均价": "entry_price",
    "持仓均价": "entry_price",
    "当前价格": "last_price",
    "标记价格": "mark_price",
    "保证金": "margin",
    "实际杠杆": "eff_leverage",
    "强平价格": "liq_price",
    "浮动收益": "upnl",
    "已实现盈亏": "realized_pnl",
}


def parse_num(s):
    """取字符串里第一个数字；含“待”等占位或无数字时返回 None。"""
    if not s or "待" in s:
        return None
    m = NUM_RE.search(s)
    if not m:
        return None
    sign, ip, frac, n, rest = m.groups()
    ip = ip.replace(",", "")
    if n:  # 0.0{2}37137043 -> 0.00 + 37137043
        frac = frac[:-1] + frac[-1:] * int(n) + rest
    v = float(f"{ip}.{frac}" if frac else ip)
    return -v if sign == "-" else v


def parse_pct(s):
    m = PCT_RE.search(s or "")
    return float(m.group(1).replace(",", "")) if m else None


def _action_key(key):
    """动作区字段名 -> 列名；未知返回 None（进 extra）。"""
    if key in ("开仓量", "加仓量", "减仓量", "平仓量", "平仓数量"):
        return "qty"
    if key == "开仓均价":  # "已全部平仓"模板里指平仓前的持仓均价
        return "avg_price"
    if key == "已实现盈亏":
        return "realized_pnl"
    if key == "原仓位":
        return "prev_qty"
    if key == "现仓位":
        return "new_qty"
    if key.startswith("本次") and key.endswith("均价"):
        return "fill_price"
    if key.endswith("持仓均价"):
        return "avg_price"
    if key == "本次已实现盈亏":
        return "realized_pnl"
    if key == "标记价格":
        return "mark_price"
    if key == "仓位模式":
        return "margin_mode"
    return None


def summary(parsed):
    """一行日志摘要；ignored 返回 None。"""
    kind = parsed["kind"]
    if kind == "action":
        a = parsed["action"]
        s = f"动作 {a['action']} {a['symbol']} {a['side']}"
        if a.get("qty") is not None:
            s += f" 数量={a['qty']:.10g}"
        if a.get("prev_qty") is not None:
            s += f" 仓位 {a['prev_qty']:.10g}→{a.get('new_qty') or 0:.10g}"
        if a.get("fill_price") is not None:
            s += f" 均价={a['fill_price']:.10g}"
        return s + (" (待确认)" if a["pending"] else "")
    if kind == "snapshot":
        return f"持仓快照 {len(parsed['positions'])} 个持仓"
    if kind == "unparsed":
        return "含频道标识但未能解析，原文已保存，请检查模板是否变化"
    return None


def parse(text):
    """返回 dict：kind = action / snapshot / unparsed / ignored。"""
    text = (text or "").replace("\r", "")
    if TAG not in text:
        return {"kind": "ignored"}

    header = HEADER_RE.search(text)
    if header:
        kind = "action"
    elif "全部持仓" in text:
        kind = "snapshot"
    else:
        return {"kind": "unparsed"}

    action = None
    if header:
        act, symbol, side = header.groups()
        action = {
            "action": ACTIONS[act],
            "symbol": symbol,
            "side": SIDES.get(side),
            "full_close": int("已全部平仓" in text),
            "pending": 0,
            "event_time": None,
            "extra": {},
        }
        t = TIME_RE.search(text)
        if t:
            y, mo, d, hms = t.groups()
            action["event_time"] = f"{y}-{mo}-{d}T{hms}+08:00"

    positions, account, cur = [], {}, None
    for line in text.split("\n"):
        line = line.strip()
        m = POS_FULL_RE.match(line)
        if m:
            cur = {"symbol": m[1], "margin_mode": MARGIN_MODES.get(m[2], m[2]),
                   "leverage": float(m[3]), "extra": {}}
            positions.append(cur)
            continue
        m = POS_SHORT_RE.match(line)
        if m:
            cur = {"symbol": m[1], "side": SIDES[m[2]], "extra": {}}
            if m[3]:
                cur["margin_mode"] = MARGIN_MODES[m[3]]
            positions.append(cur)
            continue

        for key, val in KV_RE.findall(line):
            key, val = key.strip(), val.strip().rstrip("·→ ").strip()
            if key == TAG or not val:
                continue
            if key in ACCOUNT_KEYS:
                account[ACCOUNT_KEYS[key]] = parse_num(val)
            elif cur is not None:
                if key == "方向":
                    cur["side"] = next((v for k, v in SIDES.items() if k in val), None)
                elif key in POSITION_KEYS:
                    col = POSITION_KEYS[key]
                    cur[col] = parse_num(val)
                    if col == "upnl":
                        cur["upnl_pct"] = parse_pct(val)
                else:
                    cur["extra"][key] = val
            elif action is not None:
                col = _action_key(key)
                if key == "方向":
                    action["side"] = next((v for k, v in SIDES.items() if k in val), action["side"])
                elif key == "币种":
                    m = COIN_RE.match(val)
                    if m:
                        action["symbol"] = action["symbol"] or m[1]
                        if m[2]:
                            action["margin_mode"] = MARGIN_MODES[m[2]]
                elif col == "margin_mode":
                    action[col] = MARGIN_MODES.get(val, val)
                elif col:
                    action[col] = parse_num(val)
                    if action[col] is None and "待" in val:
                        action["pending"] = 1
                else:
                    action["extra"][key] = val

    if "position_count" in account and account["position_count"] is not None:
        account["position_count"] = int(account["position_count"])
    else:
        account["position_count"] = len(positions)

    if action is not None:
        if action["action"] == "close" and action.get("new_qty") == 0:
            action["full_close"] = 1
        if not action["symbol"] or not action["side"]:  # 关键字段缺失，不能用于跟单
            return {"kind": "unparsed"}

    return {"kind": kind, "action": action, "positions": positions, "account": account,
            "has_positions": bool(HAS_POSITIONS_RE.search(text))}

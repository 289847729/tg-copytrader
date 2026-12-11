import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_messages (
    chat_id INTEGER, msg_id INTEGER, sent_at TEXT, edited_at TEXT,
    text TEXT, status TEXT,
    PRIMARY KEY (chat_id, msg_id)
);
CREATE TABLE IF NOT EXISTS trade_actions (
    chat_id INTEGER, msg_id INTEGER, sent_at TEXT, event_time TEXT,
    action TEXT, symbol TEXT, side TEXT,
    qty REAL, prev_qty REAL, new_qty REAL,
    fill_price REAL, avg_price REAL, realized_pnl REAL, mark_price REAL,
    margin_mode TEXT, full_close INTEGER, pending INTEGER, extra_json TEXT,
    PRIMARY KEY (chat_id, msg_id)
);
CREATE TABLE IF NOT EXISTS position_snapshots (
    chat_id INTEGER, msg_id INTEGER, idx INTEGER, sent_at TEXT,
    symbol TEXT, side TEXT, margin_mode TEXT, leverage REAL,
    qty REAL, entry_price REAL, last_price REAL, mark_price REAL,
    margin REAL, eff_leverage REAL, liq_price REAL,
    upnl REAL, upnl_pct REAL, realized_pnl REAL, extra_json TEXT,
    PRIMARY KEY (chat_id, msg_id, idx)
);
-- 变更日志：每次写入（新消息或编辑）追加一行，网页靠 seq 做增量拉取
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, msg_id INTEGER
);
-- 键值状态：最后一次成功抓取时间、跟单引擎状态等
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
-- 跟单日志：订单（拟下单/已下单/失败）、跳过原因、告警
CREATE TABLE IF NOT EXISTS copy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, mode TEXT, msg_id INTEGER, symbol TEXT,
    kind TEXT, side TEXT, qty REAL, price REAL, reduce_only INTEGER, message TEXT
);
-- 网页上"待你决定"的选择，由跟单线程读取执行
CREATE TABLE IF NOT EXISTS copy_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, symbol TEXT, decision TEXT, done INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS account_snapshots (
    chat_id INTEGER, msg_id INTEGER, sent_at TEXT,
    position_count INTEGER, margin_total REAL, upnl_total REAL, realized_total REAL,
    PRIMARY KEY (chat_id, msg_id)
);
"""

TABLES = ["raw_messages", "trade_actions", "position_snapshots", "account_snapshots"]


def connect(path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")  # 抓取线程写、网页线程读互不阻塞
    conn.executescript(SCHEMA)
    if conn.execute("SELECT 1 FROM events LIMIT 1").fetchone() is None:  # 旧库补建变更日志
        conn.execute("INSERT INTO events(chat_id, msg_id) "
                     "SELECT chat_id, msg_id FROM raw_messages ORDER BY sent_at, msg_id")
        conn.commit()
    return conn


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(conn, key, value):
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (key, json.dumps(value, ensure_ascii=False)))


def _rows(conn, sql, params=()):
    cur = conn.execute(sql, params)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def feed(conn, after=0, limit=100):
    """返回 (cursor, items)：seq > after 的新增或被编辑的消息，按变更先后倒序。"""
    cursor = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
    keys = conn.execute(
        "SELECT chat_id, msg_id FROM events WHERE seq > ? AND seq <= ? "
        "GROUP BY chat_id, msg_id ORDER BY MAX(seq) DESC LIMIT ?", (after, cursor, limit)).fetchall()
    items = []
    for chat_id, msg_id in keys:
        raw = _rows(conn, "SELECT * FROM raw_messages WHERE chat_id=? AND msg_id=?", (chat_id, msg_id))
        if not raw:
            continue
        act = _rows(conn, "SELECT * FROM trade_actions WHERE chat_id=? AND msg_id=?", (chat_id, msg_id))
        item = {**raw[0], "key": f"{chat_id}:{msg_id}", "action": act[0] if act else None}
        if item["action"]:
            item["action"]["extra"] = json.loads(item["action"].pop("extra_json") or "{}")
        items.append(item)
    return cursor, items


def latest_state(conn):
    """最新一条带账户信息的消息对应的持仓与账户快照。"""
    acc = _rows(conn, "SELECT * FROM account_snapshots ORDER BY sent_at DESC, msg_id DESC LIMIT 1")
    if not acc:
        return None
    a = acc[0]
    positions = _rows(conn, "SELECT * FROM position_snapshots WHERE chat_id=? AND msg_id=? ORDER BY idx",
                      (a["chat_id"], a["msg_id"]))
    for p in positions:
        p.pop("extra_json", None)
    return {"account": a, "positions": positions}


def _insert(conn, table, row):
    cols = ",".join(row)
    marks = ",".join("?" * len(row))
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))


def save(conn, chat_id, msg_id, sent_at, edited_at, text, parsed):
    """按 (chat_id, msg_id) 覆盖写入；消息被编辑时重复调用即可。"""
    key = {"chat_id": chat_id, "msg_id": msg_id}
    with conn:
        for t in TABLES:
            conn.execute(f"DELETE FROM {t} WHERE chat_id=? AND msg_id=?", (chat_id, msg_id))
        _insert(conn, "raw_messages", {**key, "sent_at": sent_at, "edited_at": edited_at,
                                       "text": text, "status": parsed["kind"]})
        conn.execute("INSERT INTO events(chat_id, msg_id) VALUES (?, ?)", (chat_id, msg_id))
        if parsed["kind"] not in ("action", "snapshot"):
            return

        a = parsed["action"]
        if a:
            extra = a.pop("extra")
            _insert(conn, "trade_actions", {**key, "sent_at": sent_at, **a,
                                            "extra_json": json.dumps(extra, ensure_ascii=False)})
        for i, p in enumerate(parsed["positions"]):
            extra = p.pop("extra")
            _insert(conn, "position_snapshots", {**key, "idx": i, "sent_at": sent_at, **p,
                                                 "extra_json": json.dumps(extra, ensure_ascii=False)})
        _insert(conn, "account_snapshots", {**key, "sent_at": sent_at, **parsed["account"]})

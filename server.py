"""本地网页：实时显示抓到的交易消息和跟单状态。默认同时在后台线程里运行抓取和跟单（模式见 TRADE_MODE）。

    python3 server.py                 # 抓取 + 跟单 + 网页，访问 http://127.0.0.1:8000
    python3 server.py --no-trade      # 不跟单，只抓取和看消息
    python3 server.py --no-fetch      # 不抓取（抓取由 web_monitor.py 另行运行）
"""
import argparse
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import config
import db

INDEX = Path(__file__).parent / "static" / "index.html"
log = logging.getLogger("server")
last_fetch = {"at": None, "error": None}  # 抓取线程写，网页读


def fetch_loop(backfill_days):
    import web_monitor  # 只在需要抓取时才导入

    conn = db.connect(config.DB_PATH)
    if backfill_days:
        try:
            web_monitor.backfill(conn, backfill_days)
        except Exception as e:
            log.warning("历史回填失败：%s", e)
    while True:
        try:
            web_monitor.store(conn, web_monitor.fetch())
            last_fetch.update(at=time.time(), error=None)
            db.set_meta(conn, "last_fetch_ok", last_fetch["at"])
        except Exception as e:
            last_fetch["error"] = str(e)
            log.warning("抓取失败：%s", e)
        time.sleep(web_monitor.POLL_SECONDS)


def trade_loop(delay):
    import trader

    time.sleep(delay)  # 等回填先完成，避免把回填的旧消息当成新信号
    trader.run_forever()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 不打印每个请求
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            return
        if url.path not in ("/api/feed", "/api/state", "/api/copy"):
            self._send(404, b"not found", "text/plain")
            return
        conn = sqlite3.connect(config.DB_PATH, timeout=10)
        try:
            if url.path == "/api/feed":
                after = int(parse_qs(url.query).get("after", ["0"])[0])
                cursor, items = db.feed(conn, after)
                self._json({"cursor": cursor, "items": items})
            elif url.path == "/api/state":
                self._json({"state": db.latest_state(conn), "fetch": last_fetch})
            else:
                state = db.get_meta(conn, "copy_state")
                mode = (state or {}).get("mode", config.TRADE_MODE)
                events = db._rows(conn, "SELECT * FROM copy_events WHERE mode=? ORDER BY id DESC LIMIT 80", (mode,))
                waiting = [r[0] for r in conn.execute("SELECT symbol FROM copy_decisions WHERE done=0")]
                self._json({"state": state, "events": events, "waiting": waiting})
        except ValueError:
            self._send(400, b"bad request", "text/plain")
        finally:
            conn.close()

    def do_POST(self):
        """唯一的写操作：记录你对"待你决定"币种的选择，由跟单线程执行。"""
        if urlparse(self.path).path != "/api/decide":
            self._send(404, b"not found", "text/plain")
            return
        # 只接受本页面发起的请求：浏览器跨站请求会带上别的 Origin，且无法伪造
        host = self.headers.get("Host", "")
        if self.headers.get("Origin") != f"http://{host}" or \
                not self.headers.get("Content-Type", "").startswith("application/json"):
            self._json({"error": "forbidden"}, 403)
            return
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)))
            symbol, decision = str(body["symbol"]), body["decision"]
            if decision not in ("follow", "skip") or len(symbol) > 40:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self._json({"error": "bad request"}, 400)
            return
        conn = db.connect(config.DB_PATH)
        try:
            with conn:
                conn.execute("INSERT INTO copy_decisions(ts, symbol, decision) VALUES (?,?,?)",
                             (datetime.now(timezone.utc).isoformat(timespec="seconds"), symbol, decision))
        finally:
            conn.close()
        self._json({"ok": True})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="默认只允许本机访问；页面无登录保护，不要暴露到公网")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-fetch", action="store_true", help="不启动抓取线程")
    ap.add_argument("--no-trade", action="store_true", help="不启动跟单线程")
    ap.add_argument("--backfill", type=int, default=0, metavar="N天", help="启动时先回填最近 N 天")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    db.connect(config.DB_PATH).close()  # 确保库和表已存在
    if not args.no_fetch:
        threading.Thread(target=fetch_loop, args=(args.backfill,), daemon=True).start()
    if not args.no_trade:
        threading.Thread(target=trade_loop, args=(20 if args.backfill else 3,), daemon=True).start()
        log.info("跟单线程已启动，模式：%s", config.TRADE_MODE)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    log.info("网页已启动：http://%s:%d", args.host, args.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

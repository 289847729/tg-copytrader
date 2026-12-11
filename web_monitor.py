"""通过公开频道网页 t.me/s/<频道> 轮询抓取消息，无需登录和 api_id。只用标准库。"""
import argparse
import logging
import os
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import config
import db
import signal_parser

log = logging.getLogger("web_monitor")
CHANNEL = os.getenv("CHANNEL", "aoying999")
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "15"))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124 Safari/537.36"


class PageParser(HTMLParser):
    """从频道网页中取出 [(msg_id, sent_at, text)]。"""

    def __init__(self):
        super().__init__()
        self.posts, self.cur, self.depth = [], None, 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "div" and "data-post" in a:
            self.cur = {"id": int(a["data-post"].rsplit("/", 1)[1]), "time": None, "text": []}
            self.posts.append(self.cur)
        elif self.cur is None:
            return
        elif self.depth:
            if tag == "div":
                self.depth += 1
            elif tag == "br":
                self.cur["text"].append("\n")
        elif tag == "div" and "js-message_text" in (a.get("class") or ""):
            self.depth = 1
        elif tag == "time" and self.cur["time"] is None:
            self.cur["time"] = a.get("datetime")

    def handle_endtag(self, tag):
        if self.depth and tag == "div":
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.cur["text"].append(data)


def fetch(before=None):
    url = f"https://t.me/s/{CHANNEL}" + (f"?before={before}" if before else "")
    handlers = []
    if os.getenv("PROXY"):
        handlers.append(urllib.request.ProxyHandler({"http": os.environ["PROXY"], "https": os.environ["PROXY"]}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with opener.open(req, timeout=30) as r:
        html = r.read().decode("utf-8")
    p = PageParser()
    p.feed(html)
    return [(x["id"], x["time"], "".join(x["text"]).strip()) for x in p.posts]


def store(conn, posts):
    """新消息或内容有变化（被编辑）才写入，返回写入条数。"""
    n = 0
    for msg_id, sent_at, text in posts:
        row = conn.execute("SELECT text FROM raw_messages WHERE chat_id=? AND msg_id=?",
                           (CHANNEL, msg_id)).fetchone()
        if row and row[0] == text:
            continue
        edited = datetime.now(timezone.utc).isoformat(timespec="seconds") if row else None
        parsed = signal_parser.parse(text)
        db.save(conn, CHANNEL, msg_id, sent_at, edited, text, parsed)
        s = signal_parser.summary(parsed)
        if s:
            level = logging.WARNING if parsed["kind"] == "unparsed" else logging.INFO
            log.log(level, "[%s]%s %s", msg_id, "(编辑)" if row else "", s)
        n += 1
    return n


def backfill(conn, days):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    before, total = None, 0
    while True:
        posts = fetch(before)
        if not posts:
            break
        keep = [p for p in posts if (p[1] or "") >= since]
        total += store(conn, keep)
        if len(keep) < len(posts) or min(p[0] for p in posts) <= 1:
            break
        before = min(p[0] for p in posts)
        time.sleep(2)
    log.info("历史回填完成：写入 %d 条（最近 %d 天）", total, days)


def main(args):
    conn = db.connect(config.DB_PATH)
    log.info("开始监控 https://t.me/s/%s ，每 %d 秒轮询", CHANNEL, POLL_SECONDS)
    if args.backfill:
        backfill(conn, args.backfill)
    while True:
        try:
            store(conn, fetch())
            db.set_meta(conn, "last_fetch_ok", time.time())
        except Exception as e:  # 网络抖动等，下一轮重试
            log.warning("抓取失败：%s", e)
        if args.once:
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--backfill", type=int, default=0, metavar="N天", help="启动时先回填最近 N 天历史消息")
    ap.add_argument("--once", action="store_true", help="只抓一次就退出（测试用）")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main(ap.parse_args())

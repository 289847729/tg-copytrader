"""只读监听指定 Telegram 群，提取交易信息写入 SQLite。本程序不调用任何发送消息的接口。"""
import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from telethon import TelegramClient, events

import config
import db
import signal_parser

log = logging.getLogger("monitor")


def handle(conn, chat_id, msg):
    text = msg.raw_text or ""
    parsed = signal_parser.parse(text)
    sent = msg.date.isoformat() if msg.date else None
    edited = msg.edit_date.isoformat() if msg.edit_date else None
    db.save(conn, chat_id, msg.id, sent, edited, text, parsed)

    s = signal_parser.summary(parsed)
    if s:
        log.log(logging.WARNING if parsed["kind"] == "unparsed" else logging.INFO, "[%s] %s", msg.id, s)


async def resolve_group(client, group):
    """支持 @用户名、t.me 链接、数字 ID；都不行时按群名精确匹配已加入的对话。"""
    try:
        return await client.get_entity(int(group) if group.lstrip("-").isdigit() else group)
    except (ValueError, TypeError):
        pass
    async for d in client.iter_dialogs():
        if d.name == group or str(d.id) == group:
            return d.entity
    raise SystemExit(f"找不到群：{group}，请用 --list-dialogs 查看群 ID 后填入 .env 的 GROUP")


async def main(args):
    if not config.API_ID or not config.API_HASH:
        raise SystemExit("请先在 .env 中填写 API_ID 和 API_HASH")

    client = TelegramClient(config.SESSION, config.API_ID, config.API_HASH, proxy=config.proxy())
    await client.start()  # 首次运行会在终端要求输入手机号和验证码

    if args.list_dialogs:
        async for d in client.iter_dialogs():
            if d.is_group or d.is_channel:
                print(f"{d.id}\t{d.name}")
        return

    if not config.GROUP:
        raise SystemExit("请在 .env 中填写 GROUP")
    entity = await resolve_group(client, config.GROUP)
    chat_id = entity.id
    conn = db.connect(config.DB_PATH)
    log.info("开始监控：%s (id=%s)", getattr(entity, "title", config.GROUP), chat_id)

    if args.backfill:
        since = datetime.now(timezone.utc) - timedelta(days=args.backfill)
        n = 0
        async for msg in client.iter_messages(entity, offset_date=since, reverse=True):
            handle(conn, chat_id, msg)
            n += 1
        log.info("历史回填完成：%d 条（最近 %d 天）", n, args.backfill)

    @client.on(events.NewMessage(chats=entity))
    @client.on(events.MessageEdited(chats=entity))
    async def on_message(event):
        try:
            handle(conn, chat_id, event.message)
        except Exception:
            log.exception("处理消息 %s 失败", event.message.id)

    log.info("实时监听中，Ctrl+C 退出")
    await client.run_until_disconnected()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--backfill", type=int, default=0, metavar="N天", help="启动时先回填最近 N 天历史消息")
    ap.add_argument("--list-dialogs", action="store_true", help="列出已加入的群/频道及其 ID 后退出")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main(ap.parse_args()))

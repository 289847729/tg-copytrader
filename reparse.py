"""用当前解析规则重新解析 raw_messages 中的全部原文（修改 signal_parser.py 后运行）。"""
import config
import db
import signal_parser


def main():
    conn = db.connect(config.DB_PATH)
    rows = conn.execute("SELECT chat_id, msg_id, sent_at, edited_at, text, status FROM raw_messages").fetchall()
    changed = 0
    for chat_id, msg_id, sent_at, edited_at, text, old in rows:
        parsed = signal_parser.parse(text)
        before = conn.execute("SELECT COUNT(*) FROM position_snapshots WHERE chat_id=? AND msg_id=?",
                              (chat_id, msg_id)).fetchone()[0]
        if parsed["kind"] != old or len(parsed.get("positions", [])) != before:
            db.save(conn, chat_id, msg_id, sent_at, edited_at, text, parsed)
            changed += 1
    print(f"共 {len(rows)} 条，重新解析并更新 {changed} 条")


if __name__ == "__main__":
    main()

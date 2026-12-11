"""把 SQLite 中各表导出为 CSV（utf-8-sig，Excel 可直接打开）。"""
import csv
import os

import config
import db

OUT_DIR = "data/export"


def main():
    conn = db.connect(config.DB_PATH)
    os.makedirs(OUT_DIR, exist_ok=True)
    for table in db.TABLES:
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY sent_at, msg_id")
        path = os.path.join(OUT_DIR, f"{table}.csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in cur.description])
            rows = cur.fetchall()
            w.writerows(rows)
        print(f"{path}: {len(rows)} 行")


if __name__ == "__main__":
    main()

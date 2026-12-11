"""macOS 系统弹框提醒：有事需要你人工确认时弹出，点"打开页面"直接打开监控页。

- 同一时刻的多条提醒合并成一个弹框；弹框未关闭期间新来的提醒，等它关闭后合并成下一个。
- 弹框内容来自外部消息，用 osascript 的参数传入，不拼接进脚本，避免注入。
- 只依赖系统自带的 osascript / afplay / open。开关与参数见 .env（NOTIFY、NOTIFY_URL、NOTIFY_TIMEOUT）。
"""
import logging
import queue
import subprocess
import threading
import time

import config

log = logging.getLogger("notify")
SOUND = "/System/Library/Sounds/Glass.aiff"
OPEN, LATER = "打开页面", "稍后"
SCRIPT = [
    "on run argv",
    f'display dialog (item 1 of argv) with title (item 2 of argv) buttons {{"{LATER}", "{OPEN}"}} '
    f'default button "{OPEN}" cancel button "{LATER}" with icon caution '
    "giving up after ((item 3 of argv) as integer)",
    "end run",
]

_q = queue.Queue()
_lock = threading.Lock()
_started = False


def merge(items, max_lines=8):
    """把多条 (标题, 正文) 合成一个弹框的 (标题, 正文)：去重，最多 max_lines 行。"""
    titles = list(dict.fromkeys(t for t, _ in items))
    title = titles[0] if len(titles) == 1 else "熬鹰跟单：有多项需要你处理"
    lines = list(dict.fromkeys(l.strip() for _, b in items for l in b.split("\n") if l.strip()))
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"……另有 {len(lines) - max_lines} 条，请打开页面查看"]
    return title, "\n".join(lines)


def send(title, body):
    """排队一条提醒，立即返回，不阻塞调用方。"""
    if not config.NOTIFY:
        return
    global _started
    with _lock:
        if not _started:
            threading.Thread(target=_worker, daemon=True, name="notify").start()
            _started = True
    _q.put((title, body))


def _worker():
    while True:
        items = [_q.get()]
        time.sleep(1.5)  # 等同一轮产生的其他提醒，一起合并
        while True:
            try:
                items.append(_q.get_nowait())
            except queue.Empty:
                break
        show(*merge(items))


def show(title, body):
    """显示弹框并等待；返回点击的按钮名，超时返回 'gave up'，出错返回 None。"""
    body = body[:800]
    try:
        subprocess.Popen(["afplay", SOUND], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        args = ["osascript"]
        for line in SCRIPT:
            args += ["-e", line]
        timeout = config.NOTIFY_TIMEOUT
        r = subprocess.run(args + [body, title, str(timeout)], capture_output=True, text=True,
                           timeout=timeout + 30)
    except Exception as e:
        log.warning("弹框失败：%s", e)
        return None
    out = r.stdout.strip()
    if r.returncode != 0:
        if "-128" in r.stderr:  # 点了"稍后"
            log.info("弹框已关闭（稍后）：%s", title)
            return LATER
        log.warning("弹框失败：%s", r.stderr.strip()[:200])
        return None
    if OPEN in out:
        subprocess.run(["open", config.NOTIFY_URL])
        log.info("弹框已确认，已打开页面：%s", title)
        return OPEN
    log.info("弹框超时自动关闭：%s", title)
    return "gave up"

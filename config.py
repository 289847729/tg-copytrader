import os
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # 网页方式只用标准库，没装 python-dotenv 时手动读 .env
    if os.path.exists(".env"):
        for line in open(".env", encoding="utf-8"):
            k, sep, v = line.strip().partition("=")
            if sep and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip())

API_ID = int(os.getenv("API_ID") or 0)
API_HASH = os.getenv("API_HASH", "")
GROUP = os.getenv("GROUP", "").strip()
DB_PATH = os.getenv("DB_PATH", "data/trades.db")
SESSION = "tg_monitor"  # 会在当前目录生成 tg_monitor.session，等同登录凭证，勿外传

# ===== 跟单 =====
TRADE_MODE = os.getenv("TRADE_MODE", "dry")             # dry 干跑 / testnet 测试网 / live 实盘
CAPITAL = float(os.getenv("CAPITAL", "100"))            # 你的资金（USDT）
COPY_K = float(os.getenv("COPY_K", "0.3"))              # 你的占比 = 他的占比 × k
COPY_MAX_TOTAL = float(os.getenv("COPY_MAX_TOTAL", "3.0"))  # 总占比上限（3.0 = 300%）
LEVERAGE = int(os.getenv("LEVERAGE", "3"))              # 逐仓杠杆
MAX_SLIPPAGE = float(os.getenv("MAX_SLIPPAGE", "0.005"))    # 0.5%
SIGNAL_MAX_AGE = int(os.getenv("SIGNAL_MAX_AGE", "120"))    # 秒，超过不开/不加
FEED_MAX_GAP = int(os.getenv("FEED_MAX_GAP", "60"))         # 秒，抓取断档超过则不开/不加
DAILY_LOSS = float(os.getenv("DAILY_LOSS", "0.05"))         # 当日亏损 5% 停止开/加
STOP_FILE = "STOP"                                          # 存在此文件则停止一切下单

# ===== macOS 弹框提醒 =====
NOTIFY = os.getenv("NOTIFY", "1").strip().lower() not in ("0", "", "false", "off", "no")
NOTIFY_URL = os.getenv("NOTIFY_URL", "http://127.0.0.1:8000")      # 点"打开页面"时打开的地址
NOTIFY_TIMEOUT = int(os.getenv("NOTIFY_TIMEOUT", "600"))           # 秒，弹框无人处理时自动关闭





def proxy():
    """把 PROXY=http://host:port 转成 Telethon 需要的元组，未配置返回 None。"""
    url = os.getenv("PROXY", "").strip()
    if not url:
        return None
    u = urlparse(url)
    return (u.scheme, u.hostname, u.port)

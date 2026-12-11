# 熬鹰币安实盘 · Telegram 群交易信息监控

只读监控频道，把交易动作和持仓快照解析后存入 SQLite。提供两种接入方式：

- **网页方式（推荐，当前在用）**：`web_monitor.py` 每 15 秒抓取一次公开网页 `https://t.me/s/aoying999`。不用登录，不用 api_id，只依赖 Python 标准库。
- **账号方式**：`monitor.py` 通过 Telethon 用你的账号监听，实时性更好，频道是私密的也能用。需要 api_id，见下文第 1 到 4 节。

## 0. 网页方式

```bash
cd /Users/mrfan/dev/Tg
cp .env.example .env                      # 默认已填 CHANNEL=aoying999 和代理
python3 web_monitor.py --once             # 试抓一次（网页只显示最近约 20 条）
python3 web_monitor.py --backfill 3       # 先回填最近 3 天，再持续轮询
nohup caffeinate -i python3 web_monitor.py >> data/web_monitor.log 2>&1 &   # 后台常驻
tail -f data/web_monitor.log              # 看日志
pkill -f web_monitor.py                   # 停止
```

只有新消息或内容有变化（被编辑）的消息才会写入数据库。数据怎么看，见第 5 节。

## 0.5 实时网页

```bash
python3 server.py --backfill 1      # 抓取 + 网页，浏览器打开 http://127.0.0.1:8000
python3 server.py --no-fetch        # 只开网页（抓取由 web_monitor.py 或 monitor.py 另行运行）
```

- 页面每 2 秒拉一次增量，显示账户保证金、当前持仓卡片和消息时间线。新消息高亮，标签页在后台时标题显示未读数，可在页面上打开提示音。
- 只读数据库，默认只监听 `127.0.0.1`。页面没有登录保护，不要用 `--host 0.0.0.0` 暴露到公网。
- 想看原文就勾选"显示原文"。状态栏的绿点表示抓取正常。
- 如果同时跑了 `server.py` 和 `web_monitor.py`，两者会重复抓取，只需要开其中一个。

## 0.6 跟单（默认干跑）

`server.py` 默认同时运行跟单线程。模式由 `.env` 的 `TRADE_MODE` 决定：`dry` 干跑（模拟成交）、`testnet` 测试网、`live` 实盘。参数见 `.env.example`。

**规则**
- 你的仓位名义价值 = 他的仓位占比（持仓量 × 价格 ÷ 他的账户保证金）× `COPY_K` × `CAPITAL`，所有持仓合计不超过 `COPY_MAX_TOTAL` × `CAPITAL`。
- 他新开仓：自动跟。信号过期、滑点过大、抓取断档、当日亏损超限、没有参考价时，不自动跟，转为"待你决定"。
- 他加仓：按占比重算并加上，同样受上面的条件限制。
- 他减仓：按同样的比例减。他平仓：全平。减仓和平仓不受任何条件限制，用 reduceOnly，不会反向开仓。
- 程序首次以某个模式启动时，他已有的持仓全部进入"待你决定"。在网页上点"按现价跟上"或"这一轮不跟"。不跟的币种要等他平仓、再次开仓后才会自动跟。
- 各模式的跟单状态分开保存。从干跑切到实盘后，所有已有仓位会重新进入"待你决定"，不会自动追单。
- 差额低于币安最小下单额（BTC 约 56 USDT，大多数币 5 USDT）就先不下，攒够了再下。
- 美股/韩股永续（NVDA、MU、SKHYNIX 等）是币安的 TradFi 合约，要先在币安 App 里签署相应协议才能交易。

**急停**：在项目目录执行 `touch STOP`，程序立刻停止一切下单，不会平仓。`rm STOP` 解除。

**历史回放**：检查跟单逻辑，不下单：
```bash
DB_PATH=data/replay.db python3 web_monitor.py --backfill 40 --once   # 拉全部历史到独立库
DB_PATH=data/replay.db python3 replay.py --quiet
```

**单元测试**：`python3 -m unittest discover tests`

**跟单账户不要手动交易**：程序会把它管理的币种调整到目标仓位，你手动开的同币种仓位会被它当成偏差纠正掉。建议用独立子账户。

## 0.7 开机（登录）自动启动

已配置为 macOS LaunchAgent：`~/Library/LaunchAgents/com.mrfan.tg-monitor.plist`。登录 Mac 后自动启动 `server.py --backfill 1`（抓取 + 跟单 + 网页），进程退出会在 30 秒内自动重启，日志在 `data/server.log`。

```bash
launchctl print gui/$(id -u)/com.mrfan.tg-monitor | head      # 查看状态
launchctl kickstart -k gui/$(id -u)/com.mrfan.tg-monitor      # 重启（改了代码或 .env 后用）
launchctl bootout gui/$(id -u)/com.mrfan.tg-monitor           # 停止，本次登录内不再自动拉起
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.mrfan.tg-monitor.plist   # 重新启用
rm ~/Library/LaunchAgents/com.mrfan.tg-monitor.plist          # 彻底取消开机自启（先 bootout）
```

注意：
- 是"登录后"启动，不是开机后、登录前。重启 Mac 后要先登录账户。
- 服务由 launchd 管理，`pkill` 杀掉后会被拉起来。要真正停止请用 `bootout`。
- **把 `.env` 里的 `TRADE_MODE` 改成 `testnet` 或 `live` 之前要想清楚**：改完以后每次登录都会自动按这个模式运行并下单。紧急时执行 `touch /Users/mrfan/dev/Tg/STOP` 停止下单。
- 登录自启后，停机期间错过的信号会因为超过时效而转为"待你决定"，不会自动追单。

## 0.8 macOS 弹框提醒

有事需要你人工确认时，会弹出系统弹框并响一声提示音，点"打开页面"直接打开监控页，点"稍后"关闭：

| 触发 | 弹框标题 |
|---|---|
| 某个币种进入"待你决定"（信号过期、滑点过大、启动时他已持有等） | 熬鹰跟单：需要你决定是否跟单 |
| 带频道标识的消息无法解析，或无法推出完整持仓 | 熬鹰跟单：消息需要你确认 |
| 真实下单被币安拒绝（测试网/实盘） | 熬鹰跟单：下单失败 |

- 同一时刻的多条提醒合并成一个弹框。弹框开着时新来的提醒，等它关闭后再合并弹出。
- 同一个币种的"待你决定"只提醒一次（记在数据库里，重启不会重复弹）。你做了选择或他平仓后，下次再进入才会再提醒。
- 你自己 `touch STOP` 触发的急停不弹框。
- 弹框无人处理时 10 分钟后自动关闭（`NOTIFY_TIMEOUT`），关闭后不会再次提醒，页面上仍然能看到待决定的卡片。
- 关闭弹框：`.env` 里设 `NOTIFY=0`，然后重启服务。
- 弹框用系统自带的 `osascript` 实现，不需要安装任何东西。若屏幕处于锁定状态，解锁后才会看到。
- 没有覆盖：币安网络出错（如 IP 受限）、页面里的"跟单线程出错"不会弹框。

## 1. 申请 API 凭证（一次性，仅账号方式）

1. 浏览器打开 https://my.telegram.org ，用手机号登录（验证码发到 Telegram App 里）。
2. 进入 **API development tools**，随便填 App title / Short name，平台选 Desktop，提交。
3. 记下 `api_id`（数字）和 `api_hash`。

## 2. 安装与配置

```bash
cd /Users/mrfan/dev/Tg
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # 然后编辑 .env 填 API_ID / API_HASH / PROXY
```

## 3. 首次登录并找到群

```bash
python monitor.py --list-dialogs
```

首次运行会在终端依次要求输入手机号（带 +86）、验证码，开了两步验证的还要输密码。登录后在当前目录生成 `tg_monitor.session`，**它等同于你的账号登录凭证，不要外传**。

输出是「群 ID ⇥ 群名」列表，把目标群的 ID（形如 `-100xxxxxxxxxx`）填到 `.env` 的 `GROUP=`。

## 4. 运行

```bash
python monitor.py                 # 实时监听
python monitor.py --backfill 7    # 先回填最近 7 天历史，再实时监听
```

后台常驻并防止 Mac 休眠：

```bash
nohup caffeinate -i .venv/bin/python monitor.py >> data/monitor.log 2>&1 &
tail -f data/monitor.log          # 看日志
pkill -f monitor.py               # 停止
```

## 5. 查看数据

```bash
python export.py                  # 导出到 data/export/*.csv
sqlite3 data/trades.db "SELECT event_time, action, symbol, side, qty, fill_price, avg_price FROM trade_actions ORDER BY event_time"
```

| 表 | 内容 |
|---|---|
| `raw_messages` | 群内所有消息原文；`status` = action / snapshot / unparsed / ignored |
| `trade_actions` | 开仓 open / 加仓 add / 减仓 reduce / 平仓 close；`pending=1` 表示含"待成交记录确认" |
| `position_snapshots` | 每条消息附带的逐个持仓 |
| `account_snapshots` | 账户保证金、总浮盈、总已实现盈亏 |

- 消息被编辑时按 `msg_id` 覆盖，所以"待确认"的数据后来补上了也会更新。
- 日志出现"未能解析"的告警，说明模板变了。到 `raw_messages` 里找 `status='unparsed'` 的原文，存进 `samples/`，再改 `signal_parser.py`，然后用 `python check_samples.py` 验证。

## 文件

- `signal_parser.py`：解析规则（纯函数）
- `db.py`：建表与写入
- `monitor.py`：Telegram 监听
- `export.py`：导出 CSV
- `server.py` + `static/index.html`：实时网页
- `check_samples.py` + `samples/`：样例验证

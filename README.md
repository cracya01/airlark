# airlark

追番提醒 Telegram Bot：订阅想看的番，有新的一集时把磁力链接、种子或下载链接发到 Telegram。只推送链接，不负责下载。

## 工作方式

- **订阅**：`/schedule` 列出蜜柑当季番表（按星期一到日），点名字就订阅。`/search 名字` 可以在蜜柑搜索其他番。
- **要求**：每部番可以用一句话写要求，例如“只要限制解除版”“要 1080p”。中文字幕默认就要，简中、繁中都算。
- **例行检查**：每天在 `check_times` 设定的时间，抓最近 `lookback_hours` 小时的发布，把订阅列表和所有发布标题一起交给 TypeSafe Jev 判断，再推送命中的条目。同一条资源只推一次；同一集如果有多个版本都符合要求，会全部推送。
- **补番**：订阅时或在 `/list` 里点“补发已有集数”，拉这部番在蜜柑上的全部发布，交给 Jev 筛选后推送。
- **季度番表**：每年 1、4、7、10 月的 1 号 10:00 自动发一次番表。
- **订阅到期**：订阅都按季度算，到季度末（3/31、6/30、9/30、12/31）到期，两季连播的番也一样。季度最后 `season_lead_days`（默认 14）天里订阅的，算到下一季。到期后的第一个 10:05 发提示，附“续订一季”和“现在取消”两个按钮；`renew_grace_days`（默认 7）天内不点续订，就自动取消。
- **剧场版 / 单集**：蜜柑页面写“总集数：1”的，或者在番表“剧场版”一栏的，推送过一次后自动取消订阅。
- 取消只是停用，你写的要求还保留着，点“恢复订阅”就能恢复。

### 数据源

| 来源 | 地址 | 用途 |
|---|---|---|
| ANi 官方 RSS | `https://api.ani.rip/ani-download.xml` | ANi 的繁中版本，提供直接下载链接 |
| 动漫花园动画分类 RSS | `https://share.dmhy.org/topics/rss/sort_id/2/rss.xml` | 各字幕组的发布，提供磁力链接 |
| 蜜柑计划 | 首页番表、搜索、`/RSS/Bangumi?bangumiId=` | 订阅入口、单部番的全部发布，提供磁力链接和种子 |

蜜柑页面的解析参考了 [BGmi](https://github.com/BGmi/BGmi) 的 `bgmi/website/mikan.py`。

### Jev 怎么判断

三类判断分开请求，每类只带它需要的输入：

- `choice` 哪部番：只问动漫花园和 ANi 的资源（来自某部番自己蜜柑 RSS 的资源已知是哪部番，不问）。state 是资源标题，加上每部订阅番的番名和两条不重复的蜜柑标题示例
- `noul` 中文字幕：只问已确定属于订阅番的资源。state 只有这些资源的标题
- `noul` 满足要求：只对写了要求的番、且已通过中文字幕判断的资源，按番一个请求。state 是番名、要求原文、待判资源，以及这部番蜜柑 RSS 里最近 20 条其他标题作对照（只给单条标题时，Jev 区分不出“限制解除版”这类要求）

有中文字幕，并且符合这部番的要求（没写要求就算符合），概率都不低于 `noul_threshold` 时推送。“哪部番”的资源较多时，按 `jev_batch_size`（条数）和 `jev_state_char_budget`（字符数）拆成多个请求。判定为不推送的资源会记下来，订阅和要求不变时，下次检查不再重复发给 Jev。接口文档见 [System One](https://docs.typesafe.ai/api/system-one.md)。

## 命令

| 命令 | 作用 |
|---|---|
| `/start` | 查看帮助；未配置 `owner_chat_id` 时返回你的 chat id |
| `/schedule` | 当季番表，点名字订阅 |
| `/search 名字` | 在蜜柑搜番 |
| `/list` | 我的订阅：写要求、补发已有集数、取消订阅 |
| `/check` | 立刻做一次例行检查 |

只响应 `owner_chat_id` 对应的会话。

## 部署

需要 Python 3.11 以上，用到了 `tomllib`。Bot 只往外连 Telegram、各数据源和 TypeSafe，不需要开端口，也不需要域名和 HTTPS 证书。

同一个 Bot token 只能跑一份。Telegram 同一时间只把更新交给一个轮询方，两份用同一个 token 会互相打断。

首次启动时不填 `owner_chat_id`，给 Bot 发 `/start` 拿到 chat id，填进配置后重启 Bot。

`python -m airlark` 接受 `-c <配置文件>` 和可选的 `--log-file <路径>`。不加 `--log-file` 时日志输出到 stderr；加了就写到这个文件，满 5 MB 轮转，保留 3 份旧日志。

### Linux（systemd）

```bash
sudo useradd --system --home /opt/airlark --shell /usr/sbin/nologin airlark
sudo mkdir -p /opt/airlark /etc/airlark
# 把本仓库的内容放到 /opt/airlark
sudo python3 -m venv /opt/airlark/.venv
sudo /opt/airlark/.venv/bin/pip install -r /opt/airlark/requirements.txt
sudo cp /opt/airlark/config.example.toml /etc/airlark/config.toml   # 填 token 和 key
sudo chown root:airlark /etc/airlark/config.toml && sudo chmod 640 /etc/airlark/config.toml
sudo cp /opt/airlark/deploy/airlark.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now airlark
```

数据库默认放在 `/var/lib/airlark/airlark.db`，这个目录由 systemd 的 `StateDirectory` 创建。改了配置后执行 `sudo systemctl restart airlark`。看日志：`journalctl -u airlark`。

### macOS（launchd）

[`deploy/io.github.cracya01.airlark.plist`](deploy/io.github.cracya01.airlark.plist) 是一个 launch agent：登录后启动 Bot，崩溃了会自动重启。下面假设仓库放在 `~/airlark`，放在别处的话要改 plist 里的路径。

```bash
git clone https://github.com/cracya01/airlark.git ~/airlark
cd ~/airlark
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

mkdir -p ~/Library/Application\ Support/airlark
cp config.example.toml ~/Library/Application\ Support/airlark/config.toml
chmod 600 ~/Library/Application\ Support/airlark/config.toml
```

编辑配置：填 token 和 key，把 `db_path` 改成 `"/Users/<你的用户名>/Library/Application Support/airlark/airlark.db"`（默认的 `/var/lib/airlark` 在 macOS 上不存在）。先在前台跑一次确认配置没问题，按 Ctrl-C 停止：

```bash
.venv/bin/python -m airlark -c ~/Library/Application\ Support/airlark/config.toml
```

然后安装 launch agent：

```bash
sed "s|/Users/YOU|$HOME|g" deploy/io.github.cracya01.airlark.plist > ~/Library/LaunchAgents/io.github.cracya01.airlark.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.cracya01.airlark.plist
```

| 操作 | 命令 |
|---|---|
| 重启（改了配置后） | `launchctl kickstart -k gui/$(id -u)/io.github.cracya01.airlark` |
| 停止并移除 | `launchctl bootout gui/$(id -u)/io.github.cracya01.airlark` |
| 查看状态 | `launchctl print gui/$(id -u)/io.github.cracya01.airlark` |
| 日志 | `~/Library/Logs/airlark.log`；启动阶段的错误在 `~/Library/Logs/airlark.stderr.log` |

Bot 只在你登录、Mac 没睡眠时运行。定时检查的时间点如果 Mac 在睡眠，这次检查会跳过，不会补跑；但每次检查都往回看 `lookback_hours`（默认 48）小时，第二天的检查仍然能找到这些资源。也可以随时发 `/check`。

### Windows（任务计划程序）

[`deploy/install-windows-task.ps1`](deploy/install-windows-task.ps1) 会给当前用户注册一个名为 `airlark` 的计划任务：登录时用 `pythonw.exe` 启动 Bot，不弹控制台窗口；之后每 5 分钟再启动一次，Bot 在运行时这些启动会被忽略，所以 Bot 退出了也会在 5 分钟内回来。先从 python.org 装好 Python 3.11 以上，然后在 PowerShell 里执行：

```powershell
git clone https://github.com/cracya01/airlark.git $HOME\airlark
cd $HOME\airlark
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt

mkdir $env:APPDATA\airlark
copy config.example.toml $env:APPDATA\airlark\config.toml
notepad $env:APPDATA\airlark\config.toml
```

配置里填 token 和 key，把 `db_path` 改成用正斜杠的 Windows 路径，例如 `"C:/Users/<你的用户名>/AppData/Roaming/airlark/airlark.db"`。先在前台跑一次确认配置没问题，按 Ctrl-C 停止：

```powershell
.venv\Scripts\python -m airlark -c $env:APPDATA\airlark\config.toml
```

然后安装计划任务：

```powershell
powershell -ExecutionPolicy Bypass -File deploy\install-windows-task.ps1
```

| 操作 | 命令 |
|---|---|
| 重启（改了配置后） | `Stop-ScheduledTask airlark; Start-ScheduledTask airlark` |
| 停止并移除 | `powershell -ExecutionPolicy Bypass -File deploy\install-windows-task.ps1 -Uninstall` |
| 查看状态 | `Get-ScheduledTask airlark \| Get-ScheduledTaskInfo` |
| 日志 | `%LOCALAPPDATA%\airlark\airlark.log` |

`-Config` 和 `-LogFile` 可以改默认路径。和 macOS 一样，Bot 只在你登录、电脑没睡眠时运行，睡眠时错过的检查由第二天的检查补上。

### 前台运行

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m airlark -c config.toml
```

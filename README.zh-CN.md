# airlark

[English](README.md) | 简体中文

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

一次请求的 state 包含两部分：订阅列表（番名、要求、这部番在蜜柑上的几条发布标题示例）和编了号的资源标题。每条资源问三个问题：

- `choice`：属于订阅里的哪一部番，都不是则选 `none`
- `noul`：是否带中文字幕
- `noul`：是否符合某部番的要求。只对写了要求的番提问，要求原文直接写在问题里

选中了某部番、有中文字幕，并且符合这部番的要求（没写要求就算符合），两个概率都不低于 `noul_threshold` 时推送。资源太多时，按 `jev_batch_size`（条数）和 `jev_state_char_budget`（字符数）拆成多个请求。接口文档见 [System One](https://docs.typesafe.ai/api/system-one.md)。

## 命令

| 命令 | 作用 |
|---|---|
| `/start` | 查看帮助；未配置 `owner_chat_id` 时返回你的 chat id |
| `/schedule` | 当季番表，点名字订阅 |
| `/search 名字` | 在蜜柑搜番 |
| `/list` | 我的订阅：写要求、补发已有集数、取消订阅 |
| `/check` | 立刻做一次例行检查 |

只响应 `owner_chat_id` 对应的会话。

## 部署（systemd）

需要 Python 3.11 以上，用到了 `tomllib`。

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

首次启动时不填 `owner_chat_id`，给 Bot 发 `/start` 拿到 chat id，填进配置后执行 `systemctl restart airlark`。

数据库默认放在 `/var/lib/airlark/airlark.db`，这个目录由 systemd 的 `StateDirectory` 创建。

## 本地运行

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m airlark -c config.toml
```

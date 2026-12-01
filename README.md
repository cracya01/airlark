# airlark

English | [简体中文](README.zh-CN.md)

A Telegram bot for following seasonal anime. Subscribe to the shows you watch, and when a new episode comes out the bot sends you its magnet link, torrent or download link. It only sends links; it does not download anything.

## How it works

- **Subscribing**: `/schedule` lists the current season from Mikan, grouped Monday to Sunday. Tap a title to subscribe. `/search <name>` searches Mikan for other shows.
- **Requirements**: Each show can have a one-line requirement, such as "uncensored version only" or "1080p". Chinese subtitles are always required; both Simplified and Traditional count.
- **Routine check**: At each time in `check_times`, the bot fetches releases from the last `lookback_hours` hours and sends your subscriptions together with all release titles to TypeSafe Jev, then pushes the matching ones. Each release is pushed only once. If several versions of the same episode all meet the requirement, all of them are pushed.
- **Catching up**: When you subscribe, or from "补发已有集数" (send earlier episodes) in `/list`, the bot pulls every release of that show on Mikan, has Jev filter them, and pushes the matches.
- **Season schedule**: On the 1st of January, April, July and October at 10:00, the bot sends the new season's schedule.
- **Expiry**: Subscriptions run by quarter and expire at the end of it (3/31, 6/30, 9/30, 12/31). Two-cour shows are treated the same way. A subscription made in the last `season_lead_days` days of a quarter (default 14) counts toward the next quarter. After expiry, a notice goes out at the next 10:05 with two buttons, "续订一季" (renew for a season) and "现在取消" (cancel now). If you do not renew within `renew_grace_days` days (default 7), the subscription is cancelled automatically.
- **Movies and one-off releases**: A show whose Mikan page says "总集数：1" (1 episode in total), or that is listed in the movie (剧场版) column of the schedule, is unsubscribed automatically after it has been pushed once.
- Cancelling only deactivates a subscription. Your requirement is kept, and "恢复订阅" (restore subscription) brings it back.

### Data sources

| Source | URL | Used for |
|---|---|---|
| ANi official RSS | `https://api.ani.rip/ani-download.xml` | ANi's Traditional Chinese releases, with direct download links |
| dmhy anime category RSS | `https://share.dmhy.org/topics/rss/sort_id/2/rss.xml` | Releases from subtitle groups, with magnet links |
| Mikan Project | Homepage schedule, search, `/RSS/Bangumi?bangumiId=` | Subscribing, and every release of a single show, with magnet links and torrents |

Parsing of Mikan pages follows `bgmi/website/mikan.py` in [BGmi](https://github.com/BGmi/BGmi).

### How Jev decides

The state of each request has two parts: the subscription list (title, requirement, and a few sample release titles of the show from Mikan) and the numbered release titles. Each release gets these questions:

- `choice`: which subscribed show it belongs to, or `none`
- `noul`: whether it has Chinese subtitles
- `noul`: whether it meets a show's requirement. Asked only for shows that have a requirement, with the requirement text written into the question

A release is pushed when it is matched to a show, has Chinese subtitles, and meets that show's requirement (a show without a requirement always counts as met), with both probabilities at or above `noul_threshold`. When there are many releases, they are split into several requests by `jev_batch_size` (number of releases) and `jev_state_char_budget` (characters). See [System One](https://docs.typesafe.ai/api/system-one.md) for the API.

## Commands

| Command | What it does |
|---|---|
| `/start` | Show help; if `owner_chat_id` is not set, reply with your chat id |
| `/schedule` | Current season's schedule; tap a title to subscribe |
| `/search <name>` | Search Mikan |
| `/list` | Your subscriptions: set a requirement, send earlier episodes, unsubscribe |
| `/check` | Run a routine check now |

The bot only responds to the chat set in `owner_chat_id`.

## Deployment (systemd)

Requires Python 3.11 or later (it uses `tomllib`).

```bash
sudo useradd --system --home /opt/airlark --shell /usr/sbin/nologin airlark
sudo mkdir -p /opt/airlark /etc/airlark
# Put the contents of this repository in /opt/airlark
sudo python3 -m venv /opt/airlark/.venv
sudo /opt/airlark/.venv/bin/pip install -r /opt/airlark/requirements.txt
sudo cp /opt/airlark/config.example.toml /etc/airlark/config.toml   # fill in the token and key
sudo chown root:airlark /etc/airlark/config.toml && sudo chmod 640 /etc/airlark/config.toml
sudo cp /opt/airlark/deploy/airlark.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now airlark
```

On first start, leave `owner_chat_id` empty, send `/start` to the bot to get your chat id, put it in the config, then run `systemctl restart airlark`.

The database is at `/var/lib/airlark/airlark.db` by default. systemd creates that directory through `StateDirectory`.

## Running locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m airlark -c config.toml
```

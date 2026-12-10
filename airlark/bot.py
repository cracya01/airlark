"""Telegram side: commands, buttons and scheduled jobs."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import time
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from . import sources
from .config import Config
from .db import DB
from .judge import Judge, Match

log = logging.getLogger(__name__)
SEASON_MONTHS = {1, 4, 7, 10}
MAGNET_BUDGET = 1500  # Telegram caps a message at 4096 chars; dmhy magnets carry up to ~14k of trackers


def _judge_ctx(subs: list[dict]) -> str:
    """Fingerprint of what Jev judges against: the active shows and their requirements."""
    data = sorted((s["bangumi_id"], s["name"], s["requirement"] or "") for s in subs)
    return hashlib.sha1(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _short_magnet(link: str, budget: int = MAGNET_BUDGET) -> str:
    """Keep the infohash and name, then as many trackers as fit in `budget` characters."""
    if len(link) <= budget:
        return link
    head, rest = [], []
    for part in link.removeprefix("magnet:?").split("&"):
        (rest if part.startswith("tr=") else head).append(part)
    out = "magnet:?" + "&".join(head)
    if len(out) > budget:  # absurdly long name: the infohash alone still works
        out = "magnet:?" + "&".join(p for p in head if p.startswith("xt="))
    for tr in rest:
        if len(out) + 1 + len(tr) > budget:
            break
        out += "&" + tr
    return out

HELP = (
    "airlark 追番机器人\n\n"
    "/schedule  当季番表（蜜柑），点名字订阅\n"
    "/search 名字  在蜜柑搜番并订阅\n"
    "/list  我的订阅：写要求、补发已有集数、取消\n"
    "/check  立刻检查一次最近的更新\n"
)


class Airlark:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.tz = ZoneInfo(cfg.timezone)
        self.db = DB(cfg.db_path)
        self.http = sources.client(cfg.http_proxy)
        self.judge = Judge(cfg.typesafe_api_key, cfg.jev_model, cfg.noul_threshold,
                           cfg.jev_state_char_budget, cfg.jev_batch_size, cfg.http_proxy)
        self.lock = asyncio.Lock()
        self.db.fill_missing_expiry(self._season_end())

    # ---------------------------------------------------------------- seasons
    def _season_end(self, now: datetime | None = None) -> int:
        """Unix time of the end of the quarter a subscription made `now` belongs to."""
        now = (now or datetime.now(self.tz)) + timedelta(days=self.cfg.season_lead_days)
        q_start_month = (now.month - 1) // 3 * 3 + 1
        y, m = (now.year + 1, 1) if q_start_month == 10 else (now.year, q_start_month + 3)
        return int(datetime(y, m, 1, tzinfo=self.tz).timestamp())

    def _expiry_label(self, ts: int | None) -> str:
        if not ts:
            return ""
        return (datetime.fromtimestamp(ts, self.tz) - timedelta(seconds=1)).strftime("%Y-%m-%d")

    # ------------------------------------------------------------------ helpers
    def _owner_only(self):
        if self.cfg.owner_chat_id is None:
            return filters.Chat(chat_id=[])  # nothing until configured
        return filters.Chat(chat_id=self.cfg.owner_chat_id)

    async def _send(self, app: Application, text: str, **kw) -> None:
        await app.bot.send_message(self.cfg.owner_chat_id, text, parse_mode=ParseMode.HTML,
                                   disable_web_page_preview=True, **kw)
        await asyncio.sleep(0.4)  # stay well under Telegram's per-chat rate limit

    def _fmt_release(self, m: Match, name: str) -> str:
        r = m.release
        when = r.published.astimezone(self.tz).strftime("%m-%d %H:%M")
        lines = [
            f"🐦 <b>{html.escape(name)}</b>",
            html.escape(r.title),
            f"来源：{r.source} · {when}",
        ]
        if r.link.startswith("magnet:"):
            lines.append(f"<code>{html.escape(_short_magnet(r.link))}</code>")
            if r.page and r.page.endswith(".torrent"):
                lines.append(f'<a href="{html.escape(r.page)}">种子</a>')
        else:
            lines.append(f'<a href="{html.escape(r.link)}">下载链接</a>')
        if r.page and not r.page.endswith(".torrent"):
            lines.append(f'<a href="{html.escape(r.page)}">发布页</a>')
        return "\n".join(lines)

    async def _push(self, app: Application, matches: list[Match]) -> int:
        n, shows, failed = 0, set(), []
        for m in sorted(matches, key=lambda m: m.release.published):
            if self.db.is_pushed(m.release.key):
                continue
            sub = self.db.subscription(m.bangumi_id)
            name = sub["name"] if sub else m.bangumi_id
            try:
                await self._send(app, self._fmt_release(m, name))
            except TelegramError as e:
                # One bad message must not drop the rest; unmarked, it is retried next check.
                log.warning("push failed for %r: %r", m.release.title, e)
                failed.append((m.release.title, e))
                continue
            self.db.mark_pushed(m.release.key, m.bangumi_id, m.release.title)
            n += 1
            shows.add(m.bangumi_id)
        await self._finish_movies(app, shows)
        if failed:
            lines = [f"有 {len(failed)} 条没推送成功，下次检查会重试："]
            lines += [f"· {html.escape(t)}：{html.escape(repr(e))[:200]}" for t, e in failed[:10]]
            try:
                await self._send(app, "\n".join(lines)[:4000])
            except TelegramError as e:
                log.warning("could not report push failures: %r", e)
        return n

    async def _finish_movies(self, app: Application, shows: set[str]) -> None:
        """A movie/OVA airs once: once something was pushed for it, cancel the subscription."""
        for bid in shows:
            sub = self.db.subscription(bid)
            if sub and sub["kind"] == "movie":
                self.db.unsubscribe(bid)
                kb = InlineKeyboardMarkup([[InlineKeyboardButton("恢复订阅", callback_data=f"restore:{bid}")]])
                await self._send(app, f"<b>{html.escape(sub['name'])}</b> 是剧场版/单集，已经推送，订阅已自动取消。",
                                 reply_markup=kb)

    # ------------------------------------------------------------ routine check
    async def routine_check(self, app: Application) -> str:
        async with self.lock:
            subs = self.db.subscriptions()
            if not subs:
                return "还没有订阅。"
            since = datetime.now(timezone.utc) - timedelta(hours=self.cfg.lookback_hours)
            # Each show's own Mikan feed goes first, so a release found there too keeps its
            # known show and Jev is not asked which show it is.
            tasks, feed_bid = {}, {}
            for s in subs:
                label = f"蜜柑:{s['name']}"
                feed_bid[label] = s["bangumi_id"]
                tasks[label] = sources.fetch_mikan_bangumi_rss(self.http, self.cfg.mikan_base, s["bangumi_id"])
            tasks["ANi"] = sources.fetch_ani(self.http, self.cfg.ani_rss)
            tasks["动漫花园"] = sources.fetch_dmhy(self.http, self.cfg.dmhy_rss)
            results = await asyncio.gather(*tasks.values(), return_exceptions=True)
            # Releases Jev already judged under the same subscriptions and requirements are skipped;
            # any change to those makes them judged again once.
            ctx = _judge_ctx(subs)
            judged = self.db.judged_keys(ctx)
            releases, known, refs, failed, seen, skipped = [], {}, {}, [], set(), 0
            for label, res in zip(tasks, results):
                if isinstance(res, Exception):
                    log.warning("source %s failed: %r", label, res)
                    failed.append(label)
                    continue
                if label in feed_bid:  # the show's whole feed: contrast for its requirement
                    refs[feed_bid[label]] = [r.title for r in res]
                for r in res:
                    if r.published < since or r.key in seen or self.db.is_pushed(r.key):
                        continue
                    seen.add(r.key)
                    if r.key in judged:
                        skipped += 1
                        continue
                    releases.append(r)
                    if label in feed_bid:
                        known[r.key] = feed_bid[label]
            matches = await self.judge.match(releases, subs, known, refs)
            hit = {m.release.key for m in matches}
            self.db.mark_judged([r.key for r in releases if r.key not in hit], ctx)
            self.db.prune_judged(int(time.time()) - (self.cfg.lookback_hours + 24) * 3600)
            pushed = await self._push(app, matches)
            note = (f"检查完成：最近 {self.cfg.lookback_hours} 小时 {len(releases)} 条新资源"
                    f"（另有 {skipped} 条之前已判定过），推送 {pushed} 条。")
            if failed:
                note += "\n抓取失败：" + "、".join(failed)
            return note

    async def job_check(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            note = await self.routine_check(ctx.application)
            log.info(note)
            if "抓取失败" in note:
                await self._send(ctx.application, html.escape(note))
        except Exception as e:
            log.exception("routine check failed")
            await self._send(ctx.application, f"例行检查出错：{html.escape(repr(e))[:500]}")

    async def job_expiry(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Daily: notify subscriptions whose quarter ended; cancel those not renewed in time."""
        app = ctx.application
        now = int(time.time())
        grace = self.cfg.renew_grace_days * 86400
        for s in self.db.subscriptions():
            if not s["expires_at"] or now < s["expires_at"]:
                continue
            bid, name = s["bangumi_id"], html.escape(s["name"])
            if s["notified_at"] is None:
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton("续订一季", callback_data=f"renew:{bid}"),
                    InlineKeyboardButton("现在取消", callback_data=f"unsub:{bid}"),
                ]])
                await self._send(app, f"<b>{name}</b> 的订阅已到季度末。"
                                      f"{self.cfg.renew_grace_days} 天内不点“续订一季”，就会自动取消。",
                                 reply_markup=kb)
                self.db.set_notified(bid, now)
            elif now >= s["notified_at"] + grace:
                self.db.unsubscribe(bid)
                kb = InlineKeyboardMarkup([[InlineKeyboardButton("恢复订阅", callback_data=f"restore:{bid}")]])
                await self._send(app, f"<b>{name}</b> 没有续订，已自动取消。", reply_markup=kb)

    async def job_season(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if datetime.now(self.tz).month in SEASON_MONTHS:
            await self._send(ctx.application, "新季度开始了，这是蜜柑当前的番表：")
            await self.send_schedule(ctx.application)

    # ------------------------------------------------------------- schedule/list
    def _sub_button(self, b: sources.Bangumi, subscribed: set[str]) -> InlineKeyboardButton:
        mark = "✅ " if b.bangumi_id in subscribed else ""
        return InlineKeyboardButton(f"{mark}{b.name}"[:60], callback_data=f"sub:{b.bangumi_id}")

    async def send_schedule(self, app: Application) -> None:
        shows = await sources.fetch_mikan_schedule(self.http, self.cfg.mikan_base)
        subscribed = {s["bangumi_id"] for s in self.db.subscriptions()}
        by_day: dict[int, list[sources.Bangumi]] = {}
        for b in shows:
            self.db.cache_bangumi(b.bangumi_id, b.name, b.weekday)
            by_day.setdefault(b.weekday, []).append(b)
        for wd in sources.WEEKDAY_ORDER:
            day = by_day.get(wd)
            if not day:
                continue
            kb = InlineKeyboardMarkup([[self._sub_button(b, subscribed)] for b in day])
            await self._send(app, f"<b>{sources.WEEKDAY_LABEL[wd]}</b>（{len(day)} 部，点名字订阅）",
                             reply_markup=kb)

    async def cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = update.effective_chat.id
        if self.cfg.owner_chat_id is None:
            await update.message.reply_text(
                f"你的 chat id 是 {chat_id}。把它写进配置的 owner_chat_id 后重启服务。")
            return
        if chat_id == self.cfg.owner_chat_id:
            await update.message.reply_text(HELP)

    async def cmd_schedule(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await self.send_schedule(ctx.application)

    async def cmd_search(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        kw = " ".join(ctx.args).strip()
        if not kw:
            await update.message.reply_text("用法：/search 番名")
            return
        found = await sources.search_mikan(self.http, self.cfg.mikan_base, kw)
        if not found:
            await update.message.reply_text("蜜柑上没搜到。")
            return
        subscribed = {s["bangumi_id"] for s in self.db.subscriptions()}
        for b in found:
            self.db.cache_bangumi(b.bangumi_id, b.name)
        kb = InlineKeyboardMarkup([[self._sub_button(b, subscribed)] for b in found[:30]])
        await update.message.reply_text(f"搜到 {len(found)} 部，点名字订阅：", reply_markup=kb)

    async def cmd_list(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        subs = self.db.subscriptions()
        if not subs:
            await update.message.reply_text("还没有订阅。用 /schedule 或 /search 订阅。")
            return
        for s in subs:
            wd = self.db.bangumi_weekday(s["bangumi_id"])
            day = f"（{sources.WEEKDAY_LABEL[wd]}）" if wd is not None else ""
            req = s["requirement"] or "无"
            kind = "剧场版/单集，推送后自动取消" if s["kind"] == "movie" else \
                f"到期：{self._expiry_label(s['expires_at'])}"
            await self._send(ctx.application,
                             f"<b>{html.escape(s['name'])}</b>{day}\n要求：{html.escape(req)}\n{kind}",
                             reply_markup=self._manage_kb(s["bangumi_id"]))

    async def cmd_check(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("开始检查……")
        note = await self.routine_check(ctx.application)
        await update.message.reply_text(note)

    # ---------------------------------------------------------------- callbacks
    async def on_button(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if self.cfg.owner_chat_id is None or update.effective_chat.id != self.cfg.owner_chat_id:
            await q.answer()
            return
        await q.answer()
        action, bid = q.data.split(":", 1)
        app = ctx.application
        if action == "sub":
            existing = self.db.subscription(bid)
            if existing:
                await self._send(app, f"<b>{html.escape(existing['name'])}</b> 已经订阅了。",
                                 reply_markup=self._manage_kb(bid))
                return
            page_name, total = await sources.mikan_bangumi_info(self.http, self.cfg.mikan_base, bid)
            name = self.db.bangumi_name(bid) or page_name or bid
            movie = total == 1 or self.db.bangumi_weekday(bid) == 7
            rel = await sources.fetch_mikan_bangumi_rss(self.http, self.cfg.mikan_base, bid)
            samples = list(dict.fromkeys(r.title for r in rel))[:6]
            expires = self._season_end()
            self.db.subscribe(bid, name, samples, "movie" if movie else "tv", expires)
            await self._mark_button(q, bid)
            note = ("剧场版/单集，推送过一次后自动取消订阅。" if movie
                    else f"订阅到 {self._expiry_label(expires)}，到时会提醒你续订。")
            await self._ask_requirement(app, bid, f"已订阅 <b>{html.escape(name)}</b>。{note}")
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("补发已有集数", callback_data=f"back:{bid}")]])
            await self._send(app, "已经出了几集的话，可以补发：", reply_markup=kb)
        elif action == "req":
            sub = self.db.subscription(bid)
            if sub:
                await self._ask_requirement(app, bid, f"<b>{html.escape(sub['name'])}</b>")
        elif action == "unsub":
            sub = self.db.subscription(bid)
            self.db.unsubscribe(bid)
            await self._send(app, f"已取消订阅 {html.escape(sub['name'] if sub else bid)}。")
        elif action == "back":
            await self.backfill(app, bid)
        elif action in ("renew", "restore"):
            sub = self.db.any_subscription(bid)
            if not sub:
                return
            expires = self._season_end()
            self.db.restore(bid, expires)
            verb = "续订" if action == "renew" else "恢复订阅"
            until = "" if sub["kind"] == "movie" else f"，订阅到 {self._expiry_label(expires)}"
            await self._send(app, f"已{verb} <b>{html.escape(sub['name'])}</b>{until}。")
            try:
                await q.edit_message_reply_markup(None)
            except Exception as e:
                log.info("could not clear buttons: %r", e)

    def _manage_kb(self, bid: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("写要求", callback_data=f"req:{bid}"),
            InlineKeyboardButton("补发已有集数", callback_data=f"back:{bid}"),
            InlineKeyboardButton("取消订阅", callback_data=f"unsub:{bid}"),
        ]])

    async def _mark_button(self, q, bid: str) -> None:
        """Put a ✅ on the clicked schedule/search button so the list shows what is subscribed."""
        markup = q.message.reply_markup if q.message else None
        if not markup:
            return
        rows = []
        for row in markup.inline_keyboard:
            new_row = []
            for b in row:
                if b.callback_data == f"sub:{bid}" and not b.text.startswith("✅"):
                    b = InlineKeyboardButton(f"✅ {b.text}"[:60], callback_data=b.callback_data)
                new_row.append(b)
            rows.append(new_row)
        try:
            await q.edit_message_reply_markup(InlineKeyboardMarkup(rows))
        except Exception as e:  # editing is cosmetic; never block the subscription on it
            log.info("could not mark button: %r", e)

    async def _ask_requirement(self, app: Application, bid: str, head: str) -> None:
        msg = await app.bot.send_message(
            self.cfg.owner_chat_id,
            f"{head}\n回复这条消息写这部番的要求，例如“只要限制解除版”“要 1080p”。不回复就是没有要求。",
            parse_mode=ParseMode.HTML,
            reply_markup=ForceReply(selective=False),
        )
        self.db.remember_prompt(msg.message_id, bid)

    async def on_reply(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.message
        if not msg or not msg.reply_to_message:
            return
        bid = self.db.prompt_target(msg.reply_to_message.message_id)
        if not bid or not self.db.subscription(bid):
            return
        self.db.set_requirement(bid, msg.text.strip())
        await msg.reply_text(f"要求已记下：{msg.text.strip()}")

    async def backfill(self, app: Application, bid: str) -> None:
        sub = self.db.subscription(bid)
        if not sub:
            return
        async with self.lock:
            feed = await sources.fetch_mikan_bangumi_rss(self.http, self.cfg.mikan_base, bid)
            rel = [r for r in feed if not self.db.is_pushed(r.key)]
            await self._send(app, f"正在补发 {html.escape(sub['name'])}：蜜柑上有 {len(rel)} 条未推送的资源，交给 Jev 筛选……")
            matches = await self.judge.match(rel, [sub], {r.key: bid for r in rel},
                                             {bid: [r.title for r in feed]})
            n = await self._push(app, matches)
            await self._send(app, f"{html.escape(sub['name'])} 补发完成，推送 {n} 条。")

    # ------------------------------------------------------------------- wiring
    def build(self) -> Application:
        app = Application.builder().token(self.cfg.telegram_token).build()
        owner = self._owner_only()
        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("help", self.cmd_start))
        app.add_handler(CommandHandler("schedule", self.cmd_schedule, filters=owner))
        app.add_handler(CommandHandler("search", self.cmd_search, filters=owner))
        app.add_handler(CommandHandler("list", self.cmd_list, filters=owner))
        app.add_handler(CommandHandler("check", self.cmd_check, filters=owner))
        app.add_handler(CallbackQueryHandler(self.on_button))
        app.add_handler(MessageHandler(owner & filters.REPLY & filters.TEXT & ~filters.COMMAND, self.on_reply))
        app.add_error_handler(self.on_error)
        if self.cfg.owner_chat_id is not None:
            for t in self.cfg.check_times:
                hh, mm = (int(x) for x in t.split(":"))
                app.job_queue.run_daily(self.job_check, dtime(hh, mm, tzinfo=self.tz))
            app.job_queue.run_monthly(self.job_season, dtime(10, 0, tzinfo=self.tz), day=1)
            app.job_queue.run_daily(self.job_expiry, dtime(10, 5, tzinfo=self.tz))
        return app

    async def on_error(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        err = ctx.error
        if update is None and isinstance(err, NetworkError) and not isinstance(err, BadRequest):
            # Polling hiccup (connection reset, Telegram 502): the library retries by itself.
            log.warning("transient network error while polling: %r", err)
            return
        log.exception("handler error", exc_info=err)
        if self.cfg.owner_chat_id is not None:
            try:
                await self._send(ctx.application, f"出错了：{html.escape(repr(err))[:500]}")
            except TelegramError as e:
                log.warning("could not report error to owner: %r", e)

"""Ask TypeSafe Jev which releases belong to which subscription.

Three kinds of System One requests, each carrying only what its judgement needs:
  show  choice  which subscribed show a release is (or "none"). Asked only for releases from
                the general feeds (ANi, dmhy); a release from a show's own Mikan feed is known.
                State: the release titles, plus each show's name and two Mikan titles as
                examples of how the show is written.
  zh    noul    it has Chinese subtitles. Asked only for releases that belong to a subscribed
                show. State: those release titles.
  req   noul    it meets its show's requirement. Asked only for a show that has one, one
                request per show, for its releases that passed `zh`. State: the show's name,
                the requirement, the releases to judge, and other recent titles from the
                show's Mikan feed for contrast (a bare title alone scored near 0.5 either way).
API reference: https://docs.typesafe.ai/api/system-one.md
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from difflib import SequenceMatcher

import httpx

from .sources import Release

log = logging.getLogger(__name__)
API = "https://api.typesafe.ai/v1/systemone"
NONE = "none"


@dataclass
class Match:
    release: Release
    bangumi_id: str
    p_show: float
    p_zh: float
    p_req: float


SHOW_EXAMPLES = 2   # Mikan titles per show in the `show` state
REQ_REFERENCES = 20  # recent Mikan titles per show in the `req` state


def _distinct(titles: list[str], n: int) -> list[str]:
    """Up to n titles, skipping near-copies (the same release in Simplified and Traditional)."""
    out: list[str] = []
    for t in titles:
        if all(SequenceMatcher(None, t, o).ratio() < 0.85 for o in out):
            out.append(t)
            if len(out) == n:
                break
    return out


def _shows_state(subs: list[dict]) -> dict:
    return {f"s{s['bangumi_id']}": {"番名": s["name"], "标题示例": _distinct(s["sample_titles"], SHOW_EXAMPLES)}
            for s in subs}


def _show_q(rid: str, subs: list[dict]) -> dict:
    criteria = {f"s{s['bangumi_id']}": s["name"] for s in subs}
    criteria[NONE] = "以上都不是"
    return {"type": "choice", "instructions": f"`资源.{rid}` 是 `订阅` 里的哪部番", "criteria": criteria}


def _zh_q(rid: str) -> dict:
    return {"type": "noul", "instructions": f"`资源.{rid}` 带中文字幕（简体或繁体）"}


def _req_q(rid: str) -> dict:
    return {"type": "noul", "instructions": f"`资源.{rid}` 满足 `要求`"}


def _batches(releases: list[Release], subs_state: dict, budget: int, max_items: int) -> list[list[Release]]:
    base = len(json.dumps(subs_state, ensure_ascii=False))
    batches, cur, size = [], [], base
    for r in releases:
        add = len(r.title) + 16
        if cur and (size + add > budget or len(cur) >= max_items):
            batches.append(cur)
            cur, size = [], base
        cur.append(r)
        size += add
    if cur:
        batches.append(cur)
    return batches


class Judge:
    def __init__(self, api_key: str, model: str, threshold: float, char_budget: int,
                 batch_size: int = 60, proxy: str | None = None):
        self.model = model
        self.threshold = threshold
        self.char_budget = char_budget
        self.batch_size = batch_size
        self.http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(120.0),
            proxy=proxy,
        )

    async def _post(self, body: dict) -> dict:
        for attempt in range(5):
            r = await self.http.post(API, json=body)
            if r.status_code == 429:
                wait = float(r.headers.get("retry-after", 2 ** attempt))
                log.warning("Jev rate limited, retrying in %.1fs", wait)
                await asyncio.sleep(wait)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Jev HTTP {r.status_code}: {r.text[:500]}")
            return r.json()
        raise RuntimeError("Jev still rate limited after retries")

    async def _ask(self, state: dict, questions: dict, what: str) -> dict:
        data = await self._post({"model": self.model, "state": state, "questions": questions})
        log.info("Jev %s: %d questions, usage %s", what, len(questions), data.get("usage"))
        return data["answers"]

    def _chunks(self, items: list) -> list[list]:
        return [items[i:i + self.batch_size] for i in range(0, len(items), self.batch_size)]

    async def match(self, releases: list[Release], subs: list[dict],
                    known: dict[str, str] | None = None,
                    refs: dict[str, list[str]] | None = None) -> list[Match]:
        """`known`: release key -> bangumi_id, for releases from that show's own Mikan feed.
        `refs`: bangumi_id -> titles from that show's Mikan feed, newest first, used as
        contrast for the requirement question."""
        if not releases or not subs:
            return []
        known, refs = known or {}, refs or {}
        by_bid = {s["bangumi_id"]: s for s in subs}
        placed: list[tuple[Release, str, float]] = [
            (r, known[r.key], 1.0) for r in releases if r.key in known]

        # 1. show: only for releases from the general feeds.
        unknown = [r for r in releases if r.key not in known]
        if unknown:
            shows = _shows_state(subs)
            for batch in _batches(unknown, shows, self.char_budget, self.batch_size):
                rids = [f"r{i}" for i in range(len(batch))]
                ans = await self._ask({"订阅": shows, "资源": {rid: r.title for rid, r in zip(rids, batch)}},
                                      {rid: _show_q(rid, subs) for rid in rids}, "show")
                for rid, rel in zip(rids, batch):
                    choice = ans[rid]["choice"]
                    if choice != NONE:
                        placed.append((rel, choice[1:], ans[rid]["probabilities"][choice]))

        # 2. zh: only for releases that belong to a subscribed show.
        passed: list[tuple[Release, str, float, float]] = []
        for chunk in self._chunks(placed):
            rids = [f"r{i}" for i in range(len(chunk))]
            ans = await self._ask({"资源": {rid: it[0].title for rid, it in zip(rids, chunk)}},
                                  {rid: _zh_q(rid) for rid in rids}, "zh")
            for rid, (rel, bid, p_show) in zip(rids, chunk):
                if ans[rid]["noul"] >= self.threshold:
                    passed.append((rel, bid, p_show, ans[rid]["noul"]))

        # 3. req: per show that has a requirement, with that show's other titles for contrast.
        matches = [Match(rel, bid, p_show, p_zh, 1.0)
                   for rel, bid, p_show, p_zh in passed if not by_bid[bid]["requirement"]]
        for bid, sub in by_bid.items():
            todo = [it for it in passed if it[1] == bid and sub["requirement"]]
            if not todo:
                continue
            judged = {it[0].title for it in todo}
            ref = [t for t in dict.fromkeys(refs.get(bid, [])) if t not in judged][:REQ_REFERENCES]
            for chunk in self._chunks(todo):
                rids = [f"r{i}" for i in range(len(chunk))]
                state = {"番名": sub["name"], "要求": sub["requirement"],
                         "资源": {rid: it[0].title for rid, it in zip(rids, chunk)},
                         "这部番的其他发布标题": ref}
                ans = await self._ask(state, {rid: _req_q(rid) for rid in rids}, f"req {sub['name']}")
                for rid, (rel, _, p_show, p_zh) in zip(rids, chunk):
                    if ans[rid]["noul"] >= self.threshold:
                        matches.append(Match(rel, bid, p_show, p_zh, ans[rid]["noul"]))
        return matches

    async def close(self) -> None:
        await self.http.aclose()

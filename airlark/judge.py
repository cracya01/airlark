"""Ask TypeSafe Jev which releases belong to which subscription.

One System One request per batch of releases. The state carries the subscription
list and the release titles; for every release three questions are asked:
  <rid>_show  choice  which subscription it is (or "none")
  <rid>_zh    noul    it has Chinese subtitles (Simplified or Traditional)
  <rid>_req_s<id> noul it meets subscription <id>'s requirement (only for subscriptions that have one)
API reference: https://docs.typesafe.ai/api/system-one.md
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass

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


def _subs_state(subs: list[dict]) -> dict:
    out = {}
    for s in subs:
        out[f"s{s['bangumi_id']}"] = {
            "番名": s["name"],
            "用户要求": s["requirement"] or "无",
            "这部番在蜜柑上的发布标题示例": s["sample_titles"][:6],
        }
    return out


def _questions(rids: list[str], subs: list[dict]) -> dict:
    criteria = {f"s{s['bangumi_id']}": s["name"] for s in subs}
    criteria[NONE] = "不是订阅列表里任何一部番的资源"
    q = {}
    for rid in rids:
        q[f"{rid}_show"] = {
            "type": "choice",
            "instructions": f"`资源.{rid}` 是 `订阅` 里哪一部番的资源？标题可能是简体、繁体、日文、英文或罗马音。",
            "criteria": criteria,
        }
        q[f"{rid}_zh"] = {
            "type": "noul",
            "instructions": f"`资源.{rid}` 带中文字幕（简体或繁体都算）。",
        }
        # One requirement question per subscription that has one, with the text spelled out:
        # asking Jev to first look up "the requirement of whichever show this is" scored poorly.
        for s in subs:
            if s["requirement"]:
                q[f"{rid}_req_s{s['bangumi_id']}"] = {
                    "type": "noul",
                    "instructions": f"`资源.{rid}` 满足这个要求：{s['requirement']}",
                }
    return q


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

    async def match(self, releases: list[Release], subs: list[dict]) -> list[Match]:
        if not releases or not subs:
            return []
        subs_state = _subs_state(subs)
        matches: list[Match] = []
        for batch in _batches(releases, subs_state, self.char_budget, self.batch_size):
            rids = [f"r{i}" for i in range(len(batch))]
            body = {
                "model": self.model,
                "state": {
                    "订阅": subs_state,
                    "资源": {rid: r.title for rid, r in zip(rids, batch)},
                },
                "questions": _questions(rids, subs),
            }
            data = await self._post(body)
            log.info("Jev batch of %d releases, usage %s", len(batch), data.get("usage"))
            ans = data["answers"]
            for rid, rel in zip(rids, batch):
                show = ans[f"{rid}_show"]
                if show["choice"] == NONE:
                    continue
                p_show = show["probabilities"][show["choice"]]
                p_zh = ans[f"{rid}_zh"]["noul"]
                req = ans.get(f"{rid}_req_{show['choice']}")
                p_req = req["noul"] if req else 1.0
                if p_zh >= self.threshold and p_req >= self.threshold:
                    matches.append(Match(rel, show["choice"][1:], p_show, p_zh, p_req))
        return matches

    async def close(self) -> None:
        await self.http.aclose()

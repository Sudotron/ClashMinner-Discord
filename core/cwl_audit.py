"""Build a CWL audit using the bot's authenticated CoC client. No persistent storage."""
import asyncio
from datetime import datetime, timezone
from io import BytesIO

import coc
import httpx

from coc_api import CLASHKING_URL, _official_payload, format_tag
from core.cwl_lineups import render, resolve
from core.cwl_scoring import VERSION, build_report, score_player, war_time
from core.nav import NavError

HISTORY_ROUTES = ("/cwl/history?limit=12", "/war/attacks?type=cwl&limit=150",
                  "/war/attacks?type=random&limit=150")


async def read_history(client, limit, tag, route):
    try:
        async with limit:
            reply = await client.get(f"/v2/player/{format_tag(tag)}{route}")
        if reply.is_success:
            payload = reply.json()
            if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                return payload
    except (httpx.HTTPError, ValueError):
        pass
    return None


async def audit_round(client, tag, round_number=None, *, progress=None):
    if client is None:
        raise NavError("Official CoC API is disconnected.")
    try:
        group = _official_payload(await client.get_league_group(tag, lookup_cache=False,
                                                                 update_cache=False))
    except (coc.NotFound, coc.PrivateWarLog) as error:
        raise NavError("CWL group is unavailable for this clan.") from error
    if group.get("state") in {"ended", "warEnded", "notInWar"}:
        raise NavError("CWL has ended for this group.")
    rounds = group.get("rounds", [])
    published = [(i, tuple(dict.fromkeys(t for t in r["warTags"] if t != "#0")))
                 for i, r in enumerate(rounds, 1)]
    if round_number is None:
        round_number = next((i for i, tags in reversed(published) if tags), None)
    war_tags = next((tags for i, tags in published if i == round_number), ())
    if not war_tags:
        raise NavError("No published CWL lineups for that round.")

    async def get_war(tag):
        try:
            return _official_payload(await client.get_league_war(tag, lookup_cache=False,
                                                                  update_cache=False))
        except (coc.NotFound, coc.PrivateWarLog):
            return None

    if progress:
        await progress(f"👥 Loading published lineups for Round {round_number}…")
    wars = dict(zip(war_tags, await asyncio.gather(*(get_war(t) for t in war_tags))))
    lineups = resolve(group, wars, round_number)
    tags = sorted({m["tag"] for members in lineups.values() if members for m in members})
    if not tags:
        raise NavError("No published CWL lineups for that round.")
    try:
        cutoff = min([datetime.now(timezone.utc)] +
                     [war_time(w["preparationStartTime"]) for w in wars.values() if w])
        season = group["season"][:7]
    except (TypeError, KeyError, ValueError) as error:
        raise NavError("CWL group is missing season or preparation dates.") from error
    if progress:
        await progress(f"📚 Checking CWL and regular war history for {len(tags)} players…")
    async with httpx.AsyncClient(base_url=CLASHKING_URL, timeout=10) as history_client:
        limit = asyncio.Semaphore(4)

        async def histories(tag):
            return await asyncio.gather(*(read_history(history_client, limit, tag, route)
                                          for route in HISTORY_ROUTES))

        samples = await asyncio.gather(*(histories(tag) for tag in tags))
    if not any(payload is not None for sample in samples for payload in sample):
        raise NavError("ClashKing history is currently unavailable.")
    if progress:
        await progress("🧮 Organizing war records and calculating Player Strength Index (PSI)…")
    players = {tag: score_player(tag, season, cutoff, *sample) for tag, sample in zip(tags, samples)}
    if progress:
        await progress("🏆 Calculating Clan Strength Index (CSI) and ranking the matchups…")
    ranking, matchups = build_report(group, wars, lineups, players)
    names = {m["tag"]: m.get("name", m["tag"]) for lineup in lineups.values()
             if lineup for m in lineup}
    for clan in ranking:
        for player in clan["players"]:
            player["name"] = names[player["tag"]]
    return dict(version=VERSION, season=season, round=round_number, cutoff=cutoff.isoformat(),
                clans=ranking, matchups=matchups)


def chart(report, tag):
    image = BytesIO()
    rows = report["clans"]
    render(rows, tag, image, "Supercell + ClashKing",
           maximum=max(row["max_csi"] or 0 for row in rows))
    return image.getvalue()

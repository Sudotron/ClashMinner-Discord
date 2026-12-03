"""Deterministic lineup scores from CWL and regular war history."""
from collections import defaultdict
from datetime import date, datetime, timezone
from statistics import mean

VERSION = "csi-1.0"


def items(payload):
    rows = payload.get("items") if isinstance(payload, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def war_time(value):
    return datetime.strptime(value, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)


def quality(row):
    stars, destruction = row.get("stars"), row.get("destructionPercentage")
    if type(stars) is int and stars in range(4) and type(destruction) in (int, float) and 0 <= destruction <= 100:
        return 70 * stars / 3 + 30 * destruction / 100
    return None


def war_records(payload, tag, mode, cutoff):
    records = defaultdict(list)
    seen = set()
    for row in items(payload):
        side = row.get("side")
        if row.get("warType") != mode or side not in ("attack", "defense"):
            continue
        if row.get("attackerTag" if side == "attack" else "defenderTag") != tag:
            continue
        try:
            end = war_time(row["warEndTime"])
            key = (row["war_id"], row["attackOrder"], side)
            if end >= cutoff or key in seen or quality(row) is None:
                continue
            seen.add(key)
        except (KeyError, TypeError, ValueError):
            continue
        records[row["war_id"]].append(row)
    return records


def cwl_seasons(history, current):
    selected = {}
    for row in items(history):
        try:
            month = date.fromisoformat(row["season"][:10]).strftime("%Y-%m")
        except (KeyError, TypeError, ValueError):
            # Official groups may use YYYY-MM; ClashKing history uses YYYY-MM-DD.
            continue
        if month < current and isinstance(row.get("attacks"), list):
            selected.setdefault(month, row)
    return [selected[month] for month in sorted(selected, reverse=True)[:6]]


def mode_score(offense, defense, participation):
    if not offense:
        return None
    components = [(70, mean(quality(row) for row in offense))]
    if defense:
        components.append((20, 100 - mean(quality(row) for row in defense)))
    if participation is not None:
        components.append((10, participation * 100))
    return sum(w * value for w, value in components) / sum(w for w, _ in components)


def stats(rows, hall_difference):
    if not rows:
        return None
    duration = [r["duration"] for r in rows if type(r.get("duration")) in (int, float)
                and 0 < r["duration"] <= 180]
    return dict(count=len(rows), average_stars=mean(r["stars"] for r in rows),
                average_destruction=mean(r["destructionPercentage"] for r in rows),
                triple_rate=mean(r["stars"] == 3 for r in rows),
                average_duration=mean(duration) if duration else None,
                average_th_difference=mean(hall_difference) if hall_difference else None)


def nested(row, key, field):
    value = row.get(key)
    return value.get(field) if isinstance(value, dict) else None


def hall_gap(attacker, defender):
    return attacker - defender if type(attacker) is int and type(defender) is int else None


def battle_signature(attacking_clan, defending_clan, defender, order, row):
    return (attacking_clan, defending_clan, defender, order,
            row["stars"], row["destructionPercentage"])


def score_player(tag, current, cutoff, history, cwl_wars, regular_wars):
    seasons = cwl_seasons(history, current)
    cwl_records = war_records(cwl_wars, tag, "cwl", cutoff)
    lookup = defaultdict(set)
    for war_id, records in cwl_records.items():
        for row in records:
            if row["side"] == "attack":
                signature = battle_signature(row.get("attackingClanTag"), row.get("defendingClanTag"),
                                             row.get("defenderTag"), row["attackOrder"], row)
                lookup[(row["warEndTime"][:6], signature)].add(war_id)
    offense, cwl_gaps, matched_wars = [], [], set()
    opportunities, used = 0, 0
    for season in seasons:
        valid = {}
        malformed = False
        for row in season["attacks"]:
            if not isinstance(row, dict) or quality(row) is None or not isinstance(row.get("warTag"), str):
                malformed = True
                continue
            valid.setdefault(row["warTag"], row)
        for row in valid.values():
            offense.append(row)
            defender = nested(row, "defender", "tag")
            gap = hall_gap(season.get("townHallLevel"), nested(row, "defender", "townHallLevel"))
            if gap is not None:
                cwl_gaps.append(gap)
            signature = battle_signature(nested(season, "clan", "tag"), nested(row, "opponent", "tag"),
                                         defender, row.get("order"), row)
            month = season["season"][:7].replace("-", "")
            matches = lookup[(month, signature)]
            if len(matches) == 1:
                matched_wars.update(matches)
        missed = season.get("missedAttacks")
        if not malformed and type(missed) is int and 0 <= missed <= 7 and len(valid) + missed <= 7:
            used += len(valid)
            opportunities += len(valid) + missed

    regular = war_records(regular_wars, tag, "random", cutoff)
    latest = sorted(regular, key=lambda key: (regular[key][0]["warEndTime"], str(key)), reverse=True)[:15]

    def best_defense(wars, keys):
        defenses = []
        for key in keys:
            rows = [r for r in wars[key] if r["side"] == "defense"]
            if rows:
                defenses.append(max(rows, key=quality))
        return defenses

    def raw_stats(rows):
        gaps = (hall_gap(r.get("attackerTownhall"), r.get("defenderTownhall")) for r in rows)
        return stats(rows, [g for g in gaps if g is not None])

    cwl_def = best_defense(cwl_records, sorted(matched_wars, key=str))
    regular_def = best_defense(regular, latest)
    regular_off = [r for key in latest for r in regular[key] if r["side"] == "attack"]
    participation = used / opportunities if opportunities else None
    cwl = mode_score(offense, cwl_def, participation)
    classic = mode_score(regular_off, regular_def, None)
    available = [(w, s) for w, s in ((70, cwl), (30, classic)) if s is not None]
    psi = sum(w * s for w, s in available) / sum(w for w, _ in available) if available else None
    return dict(tag=tag, psi=psi,
                cwl=dict(score=cwl, seasons=len(seasons), offense=stats(offense, cwl_gaps),
                         defense=raw_stats(cwl_def), attacks_used=used if opportunities else None,
                         attacks_available=opportunities or None),
                regular=dict(score=classic, wars=len(latest), offense=raw_stats(regular_off),
                             defense=raw_stats(regular_def), attacks_available=None))


def build_report(group, wars, lineups, players, close_gap=2):
    clans = {}
    for clan in group["clans"]:
        tag = clan["tag"]
        lineup = lineups[tag]
        scores = [players[m["tag"]] for m in lineup] if lineup else []
        values = [p["psi"] for p in scores if p["psi"] is not None]
        size = len(lineup) if lineup else None
        status = "Unavailable" if size is None else "Ranked" if len(values) == size else "Provisional"
        clans[tag] = dict(tag=tag, name=clan["name"], csi=sum(values) if values else None,
                          max_csi=size * 100 if size else None, scored_players=len(values),
                          size=size, status=status, players=scores, rank=None)
    ranking = sorted(clans.values(), key=lambda c: (c["status"] != "Ranked", -(c["csi"] or 0), c["tag"]))
    for rank, clan in enumerate(ranking, 1):
        if clan["status"] == "Ranked":
            clan["rank"] = rank
    matchups = []
    for war_id, war in wars.items():
        if not isinstance(war, dict):
            continue
        a = clans.get(nested(war, "clan", "tag"))
        b = clans.get(nested(war, "opponent", "tag"))
        if a is None or b is None:
            continue
        row = dict(war=war_id, clans=[a["tag"], b["tag"]], favored=None)
        incomplete = [c["name"] for c in (a, b) if c["status"] != "Ranked"]
        if incomplete:
            row.update(status="Unavailable",
                       message=f"Can't predict this matchup. Not enough CWL history for {' and '.join(incomplete)}.")
        else:
            gap = abs(a["csi"] - b["csi"])
            row["gap"] = gap
            if gap < 1e-9:
                row.update(status="Even matchup", message="Even matchup")
            elif gap / a["size"] < close_gap:
                row.update(status="Close matchup", message="Close matchup")
            else:
                winner = max((a, b), key=lambda c: c["csi"])
                row.update(status="Favored", favored=winner["tag"], message=f'{winner["name"]} favored')
        matchups.append(row)
    return ranking, matchups

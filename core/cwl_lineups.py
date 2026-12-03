def resolve(group, wars, round_number):
    if not 1 <= round_number <= len(group["rounds"]):
        raise ValueError("Round outside the CWL group")
    clans = {clan["tag"]: None for clan in group["clans"]}
    for tag in set(group["rounds"][round_number - 1]["warTags"]) - {"#0"}:
        war = wars.get(tag)
        if not isinstance(war, dict) or war.get("teamSize") not in (15, 30):
            continue
        for side in (war.get("clan"), war.get("opponent")):
            if not isinstance(side, dict) or side.get("tag") not in clans:
                continue
            members = side.get("members")
            if not isinstance(members, list) or len(members) != war["teamSize"]:
                continue
            if not all(isinstance(m, dict) and isinstance(m.get("tag"), str)
                       and type(m.get("townhallLevel")) is int for m in members):
                continue
            if len({m["tag"] for m in members}) == len(members):
                clans[side["tag"]] = members
    return clans


def render(rows, requested_clan, path, source, maximum=100):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1050, 126 + 70 * len(rows)), "#f3f6fa")
    draw = ImageDraw.Draw(image)
    title = ImageFont.load_default(size=30)
    normal = ImageFont.load_default(size=18)
    small = ImageFont.load_default(size=15)
    ink = "#122337"
    muted = "#43566a"
    draw.text((36, 25), "CWL lineup strength", font=title, fill=ink)
    draw.text((36, 68), f"{source}  |  Clan Strength Index", font=small, fill=muted)
    for index, row in enumerate(rows):
        y = 104 + 70 * index
        draw.rounded_rectangle((32, y, 1018, y + 59), radius=8, fill="white")
        name = f'{row["rank"]}. {row["name"]}' if row["rank"] else row["name"]
        if len(name) > 25:
            name = name[:24] + "…"
        draw.text((48, y + 30), name, font=normal, fill=ink, anchor="lm")
        left, right = 328, 765
        draw.rounded_rectangle((left, y + 20, right, y + 40), radius=5, fill="#e3eaf0")
        value = row["csi"]
        width = round((right - left) * min(maximum, max(0, value or 0)) / maximum)
        if width:
            color = "#155e75" if row["tag"] == requested_clan else "#517895"
            draw.rounded_rectangle((left, y + 20, left + width, y + 40), radius=5, fill=color)
        label = row["status"] if value is None else f"{value:.2f}/{maximum}"
        if value is not None and row["status"] == "Provisional":
            label += " · Provisional"
        draw.text((785, y + 30), label, font=small, fill=muted, anchor="lm")
    image.save(path, format="PNG")

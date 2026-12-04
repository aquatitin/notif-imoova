"""Alerta d'ofertes noves d'Imoova (Europa) per ntfy.

Cada dia cap a les 22 h llegeix https://www.imoova.com/deals/europe i envia un
avís amb TOTES les ofertes vigents (les noves des de l'últim avís, marcades amb 🆕),
ordenades per blocs:
  1. Barcelona i Palma (origen o destinació)
  2. Viladecans, Manises, València, Perpinyà
  3. Resta d'Europa
Prioritat: 5 si hi ha BCN/Palma · 4 si hi ha novetats · 3 si no n'hi ha.
"""

import html
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

URL = "https://www.imoova.com/deals/europe"
BASE = "https://www.imoova.com"
STATE = Path(__file__).with_name("imoova_estat.json")
MADRID = ZoneInfo("Europe/Madrid")
DIGEST_HOUR = 21  # 21:50 h de Madrid + el retard habitual de GitHub ≈ 22 h

TIERS = [
    ("⭐ Barcelona / Palma", ["barcelona", "prat", "palma", "mallorca"]),
    ("🟡 Viladecans / Manises / València / Perpinyà",
     ["viladecans", "manises", "valencia", "perpignan", "perpinya"]),
]
REST_LABEL = "🌍 Resta d'Europa"
MAX_REST_LINES = 25

LINK_RE = re.compile(
    r'<a\b[^>]*href="(?P<href>(?:https://www\.imoova\.com)?'
    r'/relocations/europe/(?P<slug>[a-z0-9-]+)/(?P<id>[A-Z]+\d+))"[^>]*>'
    r"(?P<body>.*?)</a>",
    re.S,
)


def fetch(url=URL):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124 Safari/537.36",
        "Accept-Language": "en",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def clean(fragment):
    text = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def nice(slug_part):
    return " ".join(w.capitalize() for w in slug_part.split("-"))


def parse(page):
    deals = {}
    for m in LINK_RE.finditer(page):
        did, slug = m["id"], m["slug"]
        text = clean(m["body"])
        d = deals.setdefault(did, {
            "id": did,
            "slug": slug,
            "url": BASE + m["href"].replace(BASE, ""),
            "text": "",
        })
        if len(text) > len(d["text"]):
            d["text"] = text
    for d in deals.values():
        origin, _, dest = d["slug"].partition("-to-")
        d["from"], d["to"] = nice(origin), nice(dest)
        t = d.pop("text")
        route = re.search(r"(.+?)\s*→\s*(.+?)\s*Available", t)
        if route:  # tantes paraules com l'enllaç, per no arrossegar text del davant
            n_from, n_to = len(origin.split("-")), len(dest.split("-"))
            a = " ".join(route[1].split()[-n_from:])
            b = " ".join(route[2].split()[:n_to])
            if a and b:
                d["from"], d["to"] = a, b
        veh = re.match(r"(.+?) relocation from", t)
        d["vehicle"] = veh[1].strip() if veh else ""
        when = re.search(r"Available\s*(.+?\d.*?)\s+(\d+(?:\s*\+\s*\d+)?\s*(?:days?|nights?))", t)
        d["dates"] = when[1].strip() if when else ""
        d["duration"] = when[2].strip() if when else ""
    return deals


def tier(deal):
    haystack = (deal["slug"] + " " + deal["from"] + " " + deal["to"]).lower()
    haystack = haystack.replace("à", "a").replace("è", "e").replace("é", "e")
    for i, (_, words) in enumerate(TIERS):
        if any(w in haystack for w in words):
            return i
    return len(TIERS)


def line(d, new_ids, seen):
    bits = [f"{d['from']} → {d['to']}"]
    bits += [x for x in (d["vehicle"], d["dates"], d["duration"]) if x]
    if d["id"] in new_ids:
        mark = "🆕 "
    else:
        first = seen.get(d["id"], {}).get("first", "")
        mark = "• "
        if first:
            bits.append(f"des del {int(first[8:10])}/{int(first[5:7])}")
    return mark + " · ".join(bits)


def build_message(deals, new_ids, seen):
    groups = [[] for _ in range(len(TIERS) + 1)]
    # primer les noves, després per ciutat
    for d in sorted(deals, key=lambda x: (x["id"] not in new_ids, x["from"], x["to"])):
        groups[tier(d)].append(d)
    parts = []
    for i, items in enumerate(groups):
        if not items:
            continue
        label = TIERS[i][0] if i < len(TIERS) else REST_LABEL
        rows = [line(d, new_ids, seen) for d in items]
        if i == len(TIERS) and len(rows) > MAX_REST_LINES:
            extra = len(rows) - MAX_REST_LINES
            rows = rows[:MAX_REST_LINES] + [f"… i {extra} més"]
        n_new = sum(d["id"] in new_ids for d in items)
        head = f"{label} ({len(items)}" + (f", {n_new} 🆕)" if n_new else ")")
        parts.append(head + "\n" + "\n".join(rows))
    body = "\n\n".join(parts)
    if len(body.encode()) > 3800:
        body = body.encode()[:3800].decode("utf-8", "ignore") + "\n…"
    return body, groups


def notify(title, message, priority=3, tags=None, click=URL, actions=None):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print(f"[sense NTFY_TOPIC] (prioritat {priority}) {title}\n{message}\n{actions}")
        return
    payload = {"topic": topic, "title": title, "message": message,
               "priority": priority, "tags": tags or [], "click": click}
    if actions:
        payload["actions"] = actions
    req = urllib.request.Request(
        os.environ.get("NTFY_SERVER", "https://ntfy.sh"),
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(req, timeout=30).read()


def send_digest(deals, new_ids, seen):
    body, groups = build_message(deals, new_ids, seen)
    n_new, n_top = len(new_ids), len(groups[0])
    title = f"Imoova: {len(deals)} ofertes"
    title += f", {n_new} " + ("nova" if n_new == 1 else "noves") if n_new else " · cap novetat"
    if n_top:
        title += f" · {n_top} BCN/Palma"
    if n_top:
        priority, tags = 5, ["rotating_light"]
    elif n_new:
        priority, tags = 4, ["new"]
    else:
        priority, tags = 3, ["minibus"]
    featured = [d for d in groups[0] + groups[1]][:3]
    actions = [{"action": "view", "label": f"{d['from']} → {d['to']}"[:40], "url": d["url"]}
               for d in featured]
    notify(title, body, priority, tags, URL, actions or None)
    print(f"Enviat (prioritat {priority}): {title}")


def should_send(now_utc):
    """Les execucions programades només envien si toca el resum de les 22 h."""
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event != "schedule":
        return True  # execució manual: envia sempre
    sched = os.environ.get("SCHEDULE", "")  # p. ex. "50 20 * * *"
    minute, hour = (sched.split() + ["", ""])[:2]
    if not (minute.isdigit() and hour.isdigit()):
        return False
    planned = now_utc.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    if planned > now_utc + timedelta(minutes=5):  # retard que passa la mitjanit UTC
        planned -= timedelta(days=1)
    return planned.astimezone(MADRID).hour == DIGEST_HOUR


def main():
    now = datetime.now(timezone.utc)
    if not should_send(now):
        print("Aquesta hora no toca (canvi d'horari d'estiu/hivern).")
        return
    today = now.astimezone(MADRID).date().isoformat()
    state = json.loads(STATE.read_text()) if STATE.exists() else {"seen": {}}

    try:
        deals = parse(fetch())
        if not deals:
            raise RuntimeError("no s'ha trobat cap oferta a la pàgina (bloqueig o canvi de format?)")
    except Exception as e:
        notify("Imoova: el bot no ha pogut llegir la web", str(e)[:500], 3, ["warning"])
        sys.exit(f"Error: {e}")

    seen = state["seen"]
    new_ids = {did for did in deals if did not in seen}
    for did in deals:
        seen.setdefault(did, {"first": today})
        seen[did]["last"] = today
    print(f"{len(deals)} ofertes a la pàgina, {len(new_ids)} de noves.")

    send_digest(list(deals.values()), new_ids, seen)

    cutoff = (now - timedelta(days=45)).astimezone(MADRID).date().isoformat()
    state = {"seen": {k: v for k, v in seen.items() if v.get("last", today) >= cutoff}}
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

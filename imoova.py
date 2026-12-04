"""Alerta d'ofertes noves d'Imoova (Europa) per ntfy.

Cada execució llegeix https://www.imoova.com/deals/europe, guarda les ofertes
noves (identificador RLC...) a imoova_estat.json i, quan toca el resum de les
22 h (o si s'executa a mà), envia un sol avís amb les novetats ordenades per
prioritat:
  1. Barcelona i Palma (origen o destinació)
  2. Viladecans, Manises, València, Perpinyà
  3. Resta d'Europa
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
MAX_REST_LINES = 15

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


def line(d):
    bits = [f"{d['from']} → {d['to']}"]
    bits += [x for x in (d["vehicle"], d["dates"], d["duration"]) if x]
    return "• " + " · ".join(bits)


def build_message(deals):
    groups = [[] for _ in range(len(TIERS) + 1)]
    for d in sorted(deals, key=lambda x: (x["from"], x["to"])):
        groups[tier(d)].append(d)
    parts = []
    for i, items in enumerate(groups):
        if not items:
            continue
        label = TIERS[i][0] if i < len(TIERS) else REST_LABEL
        rows = [line(d) for d in items]
        if i == len(TIERS) and len(rows) > MAX_REST_LINES:
            extra = len(rows) - MAX_REST_LINES
            rows = rows[:MAX_REST_LINES] + [f"… i {extra} més"]
        parts.append(f"{label} ({len(items)})\n" + "\n".join(rows))
    body = "\n\n".join(parts)
    if len(body.encode()) > 3800:
        body = body.encode()[:3800].decode("utf-8", "ignore") + "\n…"
    top = groups[0]
    return body, groups, top


def notify(title, message, priority=3, tags=None, click=URL, actions=None):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("[sense NTFY_TOPIC] " + title + "\n" + message)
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


def send_digest(pending):
    if not pending:
        print("Cap novetat per enviar.")
        return
    body, groups, top = build_message(pending)
    n1, n2 = len(groups[0]), len(groups[1])
    title = f"Imoova: {len(pending)} " + ("oferta nova" if len(pending) == 1 else "ofertes noves")
    if n1:
        title += f" ({n1} BCN/Palma)"
    priority = 4 if n1 else 3 if n2 else 2
    tags = ["star"] if n1 else ["minibus"]
    featured = (groups[0] + groups[1])[:3]
    actions = [{"action": "view", "label": f"{d['from']} → {d['to']}"[:40], "url": d["url"]}
               for d in featured]
    click = pending[0]["url"] if len(pending) == 1 else URL
    notify(title, body, priority, tags, click, actions or None)
    print(f"Enviat: {title}")


def is_digest_run(now_utc):
    """Decideix si aquesta execució és la del resum de les 22 h."""
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event == "workflow_dispatch":
        return os.environ.get("SEND_NOW", "true") == "true"
    sched = os.environ.get("SCHEDULE", "")  # p. ex. "50 19 * * *"
    if event != "schedule" or not sched:
        return False
    minute, hour = sched.split()[:2]
    if not (minute.isdigit() and hour.isdigit()):
        return False
    planned = now_utc.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    if planned > now_utc + timedelta(minutes=5):  # retard que passa la mitjanit UTC
        planned -= timedelta(days=1)
    return planned.astimezone(MADRID).hour == DIGEST_HOUR


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone(MADRID).date().isoformat()
    first_run = not STATE.exists()
    state = {"seen": {}, "pending": []} if first_run else json.loads(STATE.read_text())

    try:
        deals = parse(fetch())
        if not deals:
            raise RuntimeError("no s'ha trobat cap oferta a la pàgina (bloqueig o canvi de format?)")
    except Exception as e:
        if is_digest_run(now):
            notify("Imoova: el bot no ha pogut llegir la web", str(e)[:500], 2, ["warning"])
        sys.exit(f"Error: {e}")

    known = state["seen"]
    pending_ids = {d["id"] for d in state["pending"]}
    new = [d for did, d in deals.items() if did not in known]
    for did in deals:
        known.setdefault(did, {"first": today})
        known[did]["last"] = today
    print(f"{len(deals)} ofertes a la pàgina, {len(new)} de noves.")

    if first_run:
        body, groups, _ = build_message(list(deals.values()))
        notify(f"Imoova: alerta activada ({len(deals)} ofertes ara mateix)",
               "A partir d'ara t'avisaré cada vespre de les noves.\n\n" + body,
               2, ["white_check_mark"])
    else:
        state["pending"] += [d for d in new if d["id"] not in pending_ids]
        if is_digest_run(now):
            send_digest(state["pending"])
            state["pending"] = []

    cutoff = (now - timedelta(days=45)).astimezone(MADRID).date().isoformat()
    state["seen"] = {k: v for k, v in known.items() if v.get("last", today) >= cutoff}
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

"""Veckobrevet "Nytt i Plex": det som lagts till i Plex senaste veckan, per person (bara bibliotek personen ser).
Valfritt: e-post och/eller notis varje fredag eftermiddag. Inställningarna ligger på användaren."""
import asyncio
import datetime
import html
import json
import logging
import time

from . import config, db, mailer, plex, webpush
from .serializers import poster_url

log = logging.getLogger("filmdilemma.news")

KEYS_FN = None          # main sätter: (user_row) -> bibliotek personen ser
SEND_WEEKDAY = 4        # fredag
SEND_HOUR = 16
DAYS = 7
_ep_cache = {}          # frozenset(nycklar) -> (tid, avsnitt)


def _now():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(config.TZ))
    except Exception:  # noqa: BLE001
        return datetime.datetime.now()


def settings(u):
    keys = u.keys()
    g = lambda k: bool(u[k]) if k in keys and u[k] else False  # noqa: E731
    return {"email": g("news_email"), "push": g("news_push"), "prompted": g("news_prompted"),
            "address": u["email"] or "", "mail_configured": mailer.configured(),
            "has_push": bool(db.connect().execute("SELECT 1 FROM push_subs WHERE user_id=? LIMIT 1",
                                                  (u["id"],)).fetchone())}


def save(user_id, email=None, push=None, prompted=None):
    conn = db.connect()
    for col, v in (("news_email", email), ("news_push", push), ("news_prompted", prompted)):
        if v is not None:
            conn.execute(f"UPDATE users SET {col}=? WHERE id=?", (1 if v else 0, user_id))
    conn.commit()


def _lid(tmdb_id, tv):
    if not tmdb_id:
        return None
    tmdb_id = int(tmdb_id)
    # plex_items sparar serier redan som lokalt id (TV_OFFSET + TMDB-id)
    return tmdb_id + db.TV_OFFSET if tv and tmdb_id < db.TV_OFFSET else tmdb_id


async def _episodes(keys):
    """Nya avsnitt i seriebiblioteken personen ser (hämtas med serverns token, filtreras på biblioteken)."""
    show_keys = {r[0] for r in db.connect().execute("SELECT key FROM plex_sections WHERE type='show'")} & set(keys)
    if not show_keys:
        return []
    ck = frozenset(show_keys)
    hit = _ep_cache.get(ck)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    try:
        items = await plex.latest(plex.ADMIN, show_keys, "episodes", 150)
    except Exception as e:  # noqa: BLE001
        log.info("Veckobrev: avsnitt kunde inte hämtas: %s", e)
        items = []
    _ep_cache[ck] = (time.time(), items)
    return items


async def digest(u, days=DAYS):
    """{since, movies:[...], shows:[...] (nya serier), episodes:[{show, count, latest, ...}]}"""
    conn = db.connect()
    keys = list(KEYS_FN(u) if KEYS_FN else [])
    since = int(time.time()) - days * 86400
    out = {"since": since, "days": days, "movies": [], "shows": [], "episodes": []}
    if not keys:
        return out
    q = ",".join("?" * len(keys))
    seen = set()
    rows = conn.execute(f"""SELECT p.type, p.title, p.year, p.tmdb_id, p.added_at, p.rating_key,
                                   m.poster_path, m.overview, m.vote_average
                            FROM plex_items p
                            LEFT JOIN movies m ON m.id = CASE WHEN p.type='show' AND p.tmdb_id < ? THEN p.tmdb_id + ? ELSE p.tmdb_id END
                            WHERE p.section_key IN ({q}) AND p.added_at >= ?
                            ORDER BY p.added_at DESC""", [db.TV_OFFSET, db.TV_OFFSET, *keys, since]).fetchall()
    for r in rows:
        tv = r["type"] == "show"
        k = ("tv" if tv else "m", r["tmdb_id"] or r["title"].lower())
        if k in seen:
            continue          # samma titel på båda servrarna
        seen.add(k)
        (out["shows"] if tv else out["movies"]).append({
            "id": _lid(r["tmdb_id"], tv), "title": r["title"], "year": r["year"], "added_at": r["added_at"],
            "poster": poster_url(r["poster_path"], "w342"), "overview": (r["overview"] or "")[:240],
            "rating": round(r["vote_average"], 1) if r["vote_average"] else None})
    # Nya avsnitt, grupperade per serie
    shows_new = {s["title"].lower() for s in out["shows"]}
    tmdb_by_rk = {str(r["rating_key"]): r["tmdb_id"] for r in
                  conn.execute(f"SELECT rating_key, tmdb_id FROM plex_items WHERE type='show' AND section_key IN ({q})", keys)}
    groups = {}
    for it in await _episodes(keys):
        if (it.get("addedAt") or 0) < since:
            continue
        name = it.get("grandparentTitle") or "Okänd serie"
        if name.lower() in shows_new:
            continue
        g = groups.get(name.lower())
        if not g:
            tm = tmdb_by_rk.get(str(it.get("grandparentRatingKey") or "").split(":")[-1]) \
                or tmdb_by_rk.get(str(it.get("grandparentRatingKey") or ""))
            mrow = conn.execute("SELECT poster_path FROM movies WHERE id=?", (_lid(tm, True),)).fetchone() if tm else None
            g = groups[name.lower()] = {"show": name, "id": _lid(tm, True), "count": 0, "eps": [],
                                        "added_at": it.get("addedAt") or 0,
                                        "poster": poster_url(mrow["poster_path"], "w342") if mrow else None}
        g["count"] += 1
        s, e = it.get("parentIndex"), it.get("index")
        if s is not None and e is not None:
            g["eps"].append((int(s), int(e)))
    for g in groups.values():
        eps = sorted(set(g.pop("eps")))
        if eps:
            g["label"] = (f"S{eps[0][0]:02d}E{eps[0][1]:02d}" if len(eps) == 1 else
                          f"S{eps[0][0]:02d}E{eps[0][1]:02d}–S{eps[-1][0]:02d}E{eps[-1][1]:02d}")
        out["episodes"].append(g)
    out["episodes"].sort(key=lambda g: g["added_at"], reverse=True)
    return out


def _count_text(d):
    parts = []
    if d["movies"]:
        parts.append(f"{len(d['movies'])} {'film' if len(d['movies']) == 1 else 'filmer'}")
    if d["shows"]:
        parts.append(f"{len(d['shows'])} {'ny serie' if len(d['shows']) == 1 else 'nya serier'}")
    n = sum(g["count"] for g in d["episodes"])
    if n:
        parts.append(f"{n} {'nytt avsnitt' if n == 1 else 'nya avsnitt'}")
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " och " + parts[-1]


# Redigerbar mall (admin). Texten fylls i med variablerna nedan; listan med titlar byggs alltid automatiskt.
DEFAULT_TEMPLATE = {
    "subject": "Nytt i Plex: {antal}",
    "greeting": "Hej {namn}!",
    "intro": "Den senaste veckan har det kommit {antal}.",
    "outro": "",
    "button": "Öppna Filmkväll",
}
TEMPLATE_LIMITS = {"subject": 150, "greeting": 150, "intro": 1500, "outro": 1500, "button": 40}
VARIABLES = {"{namn}": "personens namn", "{antal}": "t.ex. \"5 filmer och 3 nya avsnitt\"",
             "{vecka}": "veckonumret", "{datum}": "dagens datum", "{sida}": "namnet på sidan (Filmkväll)"}


def template():
    t = dict(DEFAULT_TEMPLATE)
    saved = db.get_meta("news_template")
    if isinstance(saved, str):
        try:
            saved = json.loads(saved)
        except ValueError:
            saved = None
    if isinstance(saved, dict):
        t.update({k: str(v) for k, v in saved.items() if k in DEFAULT_TEMPLATE and v is not None})
    return t


def clean_template(raw):
    out = {}
    for k, default in DEFAULT_TEMPLATE.items():
        v = (raw or {}).get(k, default)
        v = str(v if v is not None else "").replace("\r\n", "\n").strip()[:TEMPLATE_LIMITS[k]]
        if k in ("subject", "button", "greeting"):
            v = " ".join(v.split())
        if k in ("subject", "button") and not v:
            v = default
        out[k] = v
    return out


def save_template(raw):
    t = clean_template(raw)
    db.set_meta("news_template", json.dumps(t))
    return t


def _fill(text, name, d):
    now = _now()
    months = ["januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober",
              "november", "december"]
    vals = {"{namn}": name or "", "{antal}": _count_text(d) or "inget nytt", "{vecka}": str(now.isocalendar()[1]),
            "{datum}": f"{now.day} {months[now.month - 1]}", "{sida}": "Filmkväll"}
    for k, v in vals.items():
        text = text.replace(k, v)
    return text


def _paras(text, style):
    e = html.escape
    out = []
    for block in [b for b in text.split("\n\n") if b.strip()]:
        out.append(f'<p style="{style}">' + "<br>".join(e(x) for x in block.strip().split("\n")) + "</p>")
    return "".join(out)


def email_body(name, d, tpl=None):
    base = (config.PUBLIC_URL or "").rstrip("/")
    e = html.escape
    tpl = tpl or template()
    greeting = _fill(tpl["greeting"], name, d)
    intro = _fill(tpl["intro"], name, d)
    outro = _fill(tpl["outro"], name, d)
    subject = _fill(tpl["subject"], name, d)
    lines = [greeting, "", intro, ""]

    def card(title, sub, poster, href):
        img = (f'<img src="{e(poster)}" width="64" height="96" alt="" style="display:block;border-radius:6px;'
               f'width:64px;height:96px;object-fit:cover;background:#222">') if poster else \
              '<div style="width:64px;height:96px;border-radius:6px;background:#222"></div>'
        t = f'<a href="{e(href)}" style="color:#f2efe8;text-decoration:none;font-weight:700">{e(title)}</a>' if href else e(title)
        return (f'<tr><td style="padding:0 14px 14px 0;vertical-align:top;width:64px">{img}</td>'
                f'<td style="padding:0 0 14px;vertical-align:top;font-size:15px;line-height:1.4">{t}'
                f'<div style="color:#a8a49c;font-size:13px;margin-top:4px">{e(sub)}</div></td></tr>')

    blocks = []
    for label, items in (("Filmer", d["movies"]), ("Nya serier", d["shows"])):
        if not items:
            continue
        lines.append(label + ":")
        rows = []
        for it in items[:25]:
            yr = f" ({it['year']})" if it.get("year") else ""
            lines.append(f"  • {it['title']}{yr}")
            sub = " · ".join(x for x in ((str(it["year"]) if it.get("year") else ""),
                                          (f"★ {it['rating']}" if it.get("rating") else "")) if x)
            rows.append(card(it["title"], sub, it.get("poster"), f"{base}/movies/{it['id']}" if it.get("id") and base else None))
        if len(items) > 25:
            lines.append(f"  … och {len(items) - 25} till")
        lines.append("")
        blocks.append(f'<h2 style="font-size:16px;color:#f5c400;margin:26px 0 12px">{e(label)}</h2>'
                      f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%">{"".join(rows)}</table>')
    if d["episodes"]:
        lines.append("Nya avsnitt:")
        rows = []
        for g in d["episodes"][:25]:
            sub = (g.get("label") or "") + (f" · {g['count']} avsnitt" if g["count"] > 1 else "")
            lines.append(f"  • {g['show']} – {sub}")
            rows.append(card(g["show"], sub, g.get("poster"), f"{base}/movies/{g['id']}" if g.get("id") and base else None))
        lines.append("")
        blocks.append(f'<h2 style="font-size:16px;color:#f5c400;margin:26px 0 12px">Nya avsnitt</h2>'
                      f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%">{"".join(rows)}</table>')
    page = f"{base}/nytt-i-plex" if base else ""
    if outro:
        lines += [outro, ""]
    lines += [f"{tpl['button']}: {page}" if page else "", "",
              "Du får det här för att du valt veckobrevet. Stäng av det under Nytt i Plex i profilmenyn."]
    body = f"""<!doctype html><html><body style="margin:0;background:#0d0d10;font-family:Helvetica,Arial,sans-serif;color:#f2efe8">
<div style="max-width:560px;margin:0 auto;padding:32px 24px">
<p style="font-size:20px;font-weight:700;color:#f5c400;margin:0 0 18px">🎬 Nytt i Plex</p>
{f'<p style="font-size:16px;margin:0 0 6px">{e(greeting)}</p>' if greeting else ""}
{_paras(intro, "font-size:15px;line-height:1.5;margin:0 0 10px;color:#d6d2ca")}
{"".join(blocks)}
{_paras(outro, "font-size:15px;line-height:1.5;margin:22px 0 0;color:#d6d2ca")}
{f'<p style="margin:26px 0 0"><a href="{e(page)}" style="display:inline-block;background:#f5c400;color:#111;text-decoration:none;font-weight:700;padding:12px 20px;border-radius:10px">{e(tpl["button"])}</a></p>' if page else ""}
<p style="font-size:12px;color:#7d7a73;margin:28px 0 0">Du får det här för att du valt veckobrevet. Stäng av det under <i>Nytt i Plex</i> i profilmenyn.</p>
</div></body></html>"""
    return subject, "\n".join(lines), body


async def send_to(u, d=None, email=True, push=True, tpl=None):
    """Skickar veckobrevet till en person. Returnerar {"email": bool|str, "push": int} (str = felmeddelande)."""
    d = d or await digest(u)
    res = {"email": False, "push": 0, "empty": not _count_text(d)}
    if res["empty"]:
        return res
    if email and u["email"] and mailer.configured():
        subject, text, body = email_body(u["username"] or "", d, tpl)
        try:
            await mailer.send(u["email"], subject, text, body)
            res["email"] = True
        except Exception as e:  # noqa: BLE001
            log.warning("Veckobrev till användare %s: %s", u["id"], e)
            res["email"] = str(e)
    if push:
        res["push"] = await webpush.notify_users([u["id"]], "Nytt i Plex", _count_text(d).capitalize() + " den senaste veckan.",
                                                 "/nytt-i-plex", "nytt-i-plex")
    return res


async def run_weekly(force=False):
    now = _now()
    week = now.strftime("%G-%V")
    if not force:
        if now.weekday() != SEND_WEEKDAY or now.hour < SEND_HOUR or db.get_meta("news_week") == week:
            return 0
    db.set_meta("news_week", week)
    conn = db.connect()
    users = conn.execute("""SELECT * FROM users WHERE (COALESCE(news_email,0)=1 OR COALESCE(news_push,0)=1)
                            AND COALESCE(blocked,0)=0 AND COALESCE(disabled,0)=0""").fetchall()
    n = 0
    for u in users:
        try:
            r = await send_to(u, email=bool(u["news_email"]), push=bool(u["news_push"]))
            n += 1 if (r["email"] is True or r["push"]) else 0
        except Exception as e:  # noqa: BLE001
            log.warning("Veckobrev: %s", e)
    log.info("Veckobrev vecka %s skickat till %d av %d", week, n, len(users))
    return n


async def loop():
    await asyncio.sleep(120)
    while True:
        try:
            await run_weekly()
        except Exception as e:  # noqa: BLE001
            log.warning("Veckobrev: %s", e)
        await asyncio.sleep(900)

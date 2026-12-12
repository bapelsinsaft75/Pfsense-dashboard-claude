"""Filmcitat från Wikiquote (CC BY-SA) till Movie Quote Quiz.

Hämtar långsamt i bakgrunden (ett anrop åt gången, paus mellan) och följer Wikimedias regler:
tydlig User-Agent, maxlag och lång paus vid 429. Filmer i Plex och populära filmer hämtas först.
"""
import asyncio
import logging
import os
import re
import time

import httpx

from . import db

log = logging.getLogger("quotes")

API = "https://en.wikiquote.org/w/api.php"
UA = "Filmkvall/1.0 (self-hosted movie night app; quote quiz)"
ENABLED = os.environ.get("QUOTES", "on").lower() not in ("0", "off", "false", "no")
PAUSE = float(os.environ.get("QUOTES_PAUSE", "3"))      # sekunder mellan anrop
RECHECK = 120 * 86400                                    # titta igen efter 120 dagar om inget hittades
MAX_PER_MOVIE = 12

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY,
    movie_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    character TEXT,
    UNIQUE(movie_id, text)
);
CREATE INDEX IF NOT EXISTS quotes_movie ON quotes(movie_id);
CREATE TABLE IF NOT EXISTS quote_pages (
    movie_id INTEGER PRIMARY KEY,
    page TEXT,
    found INTEGER DEFAULT 0,
    checked_at INTEGER
);
"""
_ready = False


def ensure():
    global _ready
    if _ready:
        return
    conn = db.connect()
    conn.executescript(_SCHEMA)
    conn.commit()
    _ready = True


# ------------------------------------------------------------------ tolkning av wikitext

# Avsnitt som inte är repliker från filmen
_STOP = re.compile(r"^(dialogue|taglines?|cast|external links|see also|about|quotes about|"
                   r"references|notes|sources|trailers?|soundtrack)\b", re.I)


def _clean(t):
    t = re.sub(r"<ref[^>]*/>", "", t)
    t = re.sub(r"<ref[^>]*>.*?</ref>", "", t, flags=re.S)
    t = re.sub(r"<br\s*/?>", " ", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    for _ in range(3):
        t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[https?://\S+\s+([^\]]*)\]", r"\1", t)
    t = re.sub(r"\[https?://\S+\]", "", t)
    t = t.replace("'''", "").replace("''", "")
    t = t.replace("&nbsp;", " ").replace("&mdash;", "—").replace("&ndash;", "–").replace("&quot;", '"')
    return re.sub(r"\s+", " ", t).strip()


def parse(wikitext, title):
    """Repliker från en Wikiquote-filmsida: [(text, rollfigur)]. Bara enskilda repliker, inte dialoger."""
    out, char, skip = [], None, False
    title_words = [w for w in re.findall(r"[A-Za-zÀ-ÿ0-9']+", title or "") if len(w) > 3]
    for raw in (wikitext or "").splitlines():
        line = raw.rstrip()
        h = re.match(r"^(=+)\s*(.*?)\s*=+\s*$", line)
        if h:
            name = _clean(h.group(2))
            level = len(h.group(1))
            if level <= 2:
                skip = bool(_STOP.match(name))
                char = None if name.lower() in ("quotes", "") else name
            else:
                if _STOP.match(name):
                    skip = True
                elif not skip:
                    char = name
            continue
        if skip or not line.startswith("*") or line.startswith("**") or line.startswith("*:"):
            continue
        text = _clean(line[1:])
        if not text or ":" in text[:25] and re.match(r"^[A-Z][\w .'-]{0,24}:", text):
            continue   # "Namn: replik" hör till dialoger
        if not 25 <= len(text) <= 220:
            continue
        low = text.lower()
        if any(w.lower() in low for w in title_words):
            continue   # titeln i citatet avslöjar svaret
        out.append((text, char))
    seen, res = set(), []
    for t, c in out:
        if t in seen:
            continue
        seen.add(t)
        res.append((t, c))
    return res[:MAX_PER_MOVIE * 2]


def _year_ok(wikitext, year, directors):
    if not wikitext:
        return False
    if year and str(year) in wikitext[:4000]:
        return True
    return any(d and d in wikitext[:6000] for d in directors or [])


# ------------------------------------------------------------------ hämtning

async def _wikitext(client, page):
    r = await client.get(API, params={"action": "parse", "page": page, "prop": "wikitext", "redirects": 1,
                                      "format": "json", "formatversion": 2, "maxlag": 5})
    if r.status_code == 429 or (r.status_code == 200 and "maxlag" in r.text[:200]):
        raise RuntimeError("ratelimit")
    if r.status_code != 200:
        return None, None
    d = r.json()
    if "error" in d:
        return None, None
    p = d.get("parse") or {}
    return p.get("title"), p.get("wikitext")


async def fetch_movie(client, row):
    """Hitta filmens Wikiquote-sida och spara replikerna. True om något hittades."""
    title, year = row["title"], row["year"]
    directors = db.jl(row["directors"])
    tv = (row["media_type"] or "movie") == "tv"
    kind = "TV series" if tv else "film"
    cands = []
    if year:
        cands.append(f"{title} ({year} {kind})")
    cands += [f"{title} ({kind})", title]
    for page in cands:
        found_title, wt = await _wikitext(client, page)
        await asyncio.sleep(PAUSE)
        if not wt or wt.lstrip().lower().startswith("#redirect"):
            continue
        if "may refer to" in wt[:3000] or "{{disambig" in wt[:3000].lower():
            continue
        if not (year and page.startswith(f"{title} ({year} ")) and not _year_ok(wt, year, directors):
            continue
        lines = parse(wt, title)
        conn = db.connect()
        for text, char in lines[:MAX_PER_MOVIE]:
            conn.execute("INSERT OR IGNORE INTO quotes(movie_id,text,character) VALUES(?,?,?)", (row["id"], text, char))
        conn.execute("INSERT OR REPLACE INTO quote_pages(movie_id,page,found,checked_at) VALUES(?,?,?,?)",
                     (row["id"], found_title, len(lines[:MAX_PER_MOVIE]), int(time.time())))
        conn.commit()
        return bool(lines)
    conn = db.connect()
    conn.execute("INSERT OR REPLACE INTO quote_pages(movie_id,page,found,checked_at) VALUES(?,?,0,?)",
                 (row["id"], None, int(time.time())))
    conn.commit()
    return False


def _todo(limit=50):
    """Filmer att kolla: först de som finns i Plex, sedan de populäraste."""
    return db.connect().execute("""
        SELECT m.* FROM movies m LEFT JOIN quote_pages q ON q.movie_id=m.id
        WHERE (q.movie_id IS NULL OR (q.found=0 AND q.checked_at < ?))
          AND m.vote_count >= 300 AND m.title IS NOT NULL AND COALESCE(m.media_type,'movie')='movie'
        ORDER BY EXISTS(SELECT 1 FROM plex_items i WHERE i.tmdb_id=m.id) DESC, m.vote_count DESC
        LIMIT ?""", (int(time.time()) - RECHECK, limit)).fetchall()


async def loop():
    if not ENABLED:
        return
    ensure()
    await asyncio.sleep(180)
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": UA, "Accept-Encoding": "gzip"}) as client:
        while True:
            rows = _todo()
            if not rows:
                await asyncio.sleep(6 * 3600)
                continue
            for row in rows:
                try:
                    await fetch_movie(client, row)
                except RuntimeError:
                    log.info("Wikiquote ber oss vänta – pausar en timme")
                    await asyncio.sleep(3600)
                    break
                except Exception as ex:  # noqa: BLE001
                    log.info("Wikiquote: %s misslyckades: %s", row["title"], ex)
                    await asyncio.sleep(30)


def stats():
    ensure()
    c = db.connect()
    return {"quotes": c.execute("SELECT COUNT(*) FROM quotes").fetchone()[0],
            "movies": c.execute("SELECT COUNT(DISTINCT movie_id) FROM quotes").fetchone()[0],
            "checked": c.execute("SELECT COUNT(*) FROM quote_pages").fetchone()[0]}

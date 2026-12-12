"""The Fixer: filmchatt via OpenAI.

Modellen tolkar vad användaren är sugen på och svarar med en kort text, konkreta titlar och filter.
Titlarna slås upp i Filmkvälls egen databas och filtren körs mot den vanliga filmsökningen, så att
förslagen alltid går att klicka sig vidare till. Filmer som finns i Plex visas först.

Miljövariabler:
  OPENAI_API_KEY     nyckeln (krävs – utan den är The Fixer avstängd)
  OPENAI_BASE_URL    standard https://api.openai.com/v1 (går att peka mot en kompatibel tjänst)
  Tre nivåer som i originalet, var och en med egen modell och egen dagsgräns per användare (0 = obegränsat):
  FIXER_MODEL_DEEP      standard gpt-5        FIXER_LIMIT_DEEP      standard 5
  FIXER_MODEL_STANDARD  standard gpt-5-mini   FIXER_LIMIT_STANDARD  standard 5   (OPENAI_MODEL går också)
  FIXER_MODEL_QUICK     standard gpt-5-nano   FIXER_LIMIT_QUICK     standard 10
"""
import json
import logging
import os
import re
import time

import httpx

from . import db
from .search import FILTER_GROUPS, search

log = logging.getLogger("fixer")

BASE_URL = (os.environ.get("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1").rstrip("/")


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


LANES = {
    "deep": {"label": "Deep", "model": os.environ.get("FIXER_MODEL_DEEP", "").strip() or "gpt-5",
             "daily": _env_int("FIXER_LIMIT_DEEP", 5),
             "tagline": "Vassaste förslagen."},
    "standard": {"label": "Standard", "model": os.environ.get("FIXER_MODEL_STANDARD", "").strip()
                 or os.environ.get("OPENAI_MODEL", "").strip() or "gpt-5-mini",
                 "daily": _env_int("FIXER_LIMIT_STANDARD", 5),
                 "tagline": "Grundlig, tar lite tid."},
    "quick": {"label": "Quick", "model": os.environ.get("FIXER_MODEL_QUICK", "").strip() or "gpt-5-nano",
              "daily": _env_int("FIXER_LIMIT_QUICK", 10),
              "tagline": "Snabb."},
}
LANE_ORDER = ["deep", "standard", "quick"]


def lane(name):
    return name if name in LANES else "standard"


def engines_v2():
    return [{"id": k, "label": LANES[k]["label"], "tagline": LANES[k]["tagline"],
             "daily": LANES[k]["daily"] if LANES[k]["daily"] > 0 else None} for k in LANE_ORDER]


def api_key():
    return os.environ.get("OPENAI_API_KEY", "").strip()


def enabled():
    return bool(api_key())


class FixerError(Exception):
    def __init__(self, msg, status=502, code="provider_error", retry_after=None):
        super().__init__(msg)
        self.status, self.code, self.retry_after = status, code, retry_after


_SCHEMA = """
CREATE TABLE IF NOT EXISTS fixer_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    movies_json TEXT,
    params_json TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS fixer_history_user ON fixer_history(user_id, id);
CREATE TABLE IF NOT EXISTS fixer_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    prompt TEXT,
    reply TEXT,
    reason TEXT,
    note TEXT,
    created_at INTEGER NOT NULL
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


# ------------------------------------------------------------------ kvot

def _day():
    return time.strftime("%Y-%m-%d")


def used_today(user_id, ln=None):
    if ln is None:
        return sum(used_today(user_id, k) for k in LANES)
    return int(db.get_meta(f"fixer_n:{user_id}:{ln}:{_day()}", 0) or 0)


def total_today():
    return int(db.get_meta(f"fixer_total:{_day()}", 0) or 0)


def remaining(user_id, ln="standard"):
    lim = LANES[lane(ln)]["daily"]
    if lim <= 0:
        return -1
    return max(0, lim - used_today(user_id, lane(ln)))


def remaining_all(user_id):
    return {"remaining_today": remaining(user_id, "standard"), "deep_remaining_today": remaining(user_id, "deep"),
            "quick_remaining_today": remaining(user_id, "quick")}


def _count(user_id, ln):
    db.set_meta(f"fixer_n:{user_id}:{ln}:{_day()}", used_today(user_id, ln) + 1)
    db.set_meta(f"fixer_total:{_day()}", total_today() + 1)


# ------------------------------------------------------------------ instruktioner

def _system_prompt():
    genres = ", ".join(FILTER_GROUPS["subgenres"]["main"] + list(FILTER_GROUPS["subgenres"].get("parents", {}).keys()))
    themes = ", ".join(sorted({t for v in FILTER_GROUPS["theme_groups"]["groups"].values() for t in v}))
    return f"""Du är The Fixer, filmguiden i Filmkväll – en privat filmsajt kopplad till en Plex-server.
Hjälp användaren hitta något att se. Svara på samma språk som användaren (oftast svenska), kort och personligt:
högst 4–5 meningar, utan punktlistor med titlar (filmerna visas som kort under svaret).
Föreslå riktiga filmer (eller serier om användaren ber om det) som passar önskemålet. Undvik sådant användaren redan sett
när du vet om det. Avslöja inga vändningar eller slut.

Svara ALLTID med ett JSON-objekt och inget annat:
{{
  "reply": "din text till användaren",
  "titles": [{{"title": "originaltitel på engelska eller originalspråk", "year": 1999}}],
  "filters": {{
    "genres": [], "themes": [], "actors": [], "directors": [], "languages": [],
    "year_min": null, "year_max": null, "min_rating": null
  }},
  "media": "movie"
}}
- "titles": 4–10 konkreta förslag, bäst först. Tom lista om användaren bara småpratar.
- "filters": bara det som tydligt följer av önskemålet, annars tomt/null. Används för knappen "Visa alla".
  Genrer (välj bland): {genres}.
  Teman (välj bland): {themes}.
  Språk skrivs på engelska, t.ex. "Swedish", "Korean". min_rating är 0–10 (TMDB-betyg).
- "media": "tv" om användaren vill ha serier, annars "movie"."""


def _user_context(user_id):
    """Några senast sedda titlar så att förslagen blir personliga (inga namn eller kontouppgifter skickas)."""
    if not user_id:
        return ""
    conn = db.connect()
    rows = conn.execute("""SELECT m.title, m.year FROM watched w JOIN movies m ON m.id=w.movie_id
                           WHERE w.user_id=? ORDER BY w.watched_at DESC LIMIT 25""", (user_id,)).fetchall()
    liked = conn.execute("""SELECT m.title, m.year FROM ratings r JOIN movies m ON m.id=r.movie_id
                            WHERE r.user_id=? AND r.rating >= 8 ORDER BY r.created_at DESC LIMIT 15""", (user_id,)).fetchall()
    parts = []
    if rows:
        parts.append("Användaren har nyligen sett: " + "; ".join(f"{r['title']} ({r['year']})" for r in rows))
    if liked:
        parts.append("Användaren gillade särskilt: " + "; ".join(f"{r['title']} ({r['year']})" for r in liked))
    return "\n".join(parts)


# ------------------------------------------------------------------ OpenAI

async def _complete(messages, model):
    body = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(80, connect=10)) as c:
            r = await c.post(f"{BASE_URL}/chat/completions", json=body, headers=headers)
    except httpx.HTTPError as ex:
        log.warning("OpenAI gick inte att nå: %s", ex)
        raise FixerError("The Fixer når inte OpenAI just nu. Försök igen om en stund.", 503) from ex
    if r.status_code in (401, 403):
        raise FixerError("OpenAI godkände inte API-nyckeln. Kontrollera OPENAI_API_KEY på containern.", 503, "auth")
    if r.status_code == 429:
        try:
            info = r.json().get("error", {})
        except ValueError:
            info = {}
        if info.get("code") == "insufficient_quota" or info.get("type") == "insufficient_quota":
            raise FixerError("OpenAI-kontot saknar krediter. Fyll på hos OpenAI för att använda The Fixer.", 503, "quota")
        ra = r.headers.get("retry-after")
        raise FixerError("OpenAI ber oss vänta lite. Försök igen strax.", 503, "provider_error",
                         int(float(ra)) + 1 if ra and ra.replace(".", "").isdigit() else 5)
    if r.status_code == 404:
        raise FixerError(f"Modellen {model} finns inte för den här nyckeln. Byt modell med FIXER_MODEL_DEEP/STANDARD/QUICK.", 503, "model")
    if r.status_code >= 400:
        log.warning("OpenAI svarade %s: %s", r.status_code, r.text[:300])
        raise FixerError("OpenAI svarade med ett fel. Försök igen om en stund.", 502)
    try:
        content = r.json()["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError) as ex:
        raise FixerError("Oväntat svar från OpenAI.", 502) from ex
    return _parse_json(content)


def _parse_json(content):
    content = content.strip()
    m = re.search(r"\{.*\}", content, re.S)
    try:
        data = json.loads(m.group(0) if m else content)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    return {"reply": content, "titles": [], "filters": {}}


# ------------------------------------------------------------------ titlar och filter -> filmer

def _find_title(conn, title, year, media):
    if not title:
        return None
    mt = "m.media_type='tv'" if media == "tv" else "COALESCE(m.media_type,'movie')='movie'"
    rows = conn.execute(f"""SELECT m.* FROM movies m WHERE {mt} AND (m.title = ? COLLATE NOCASE OR m.original_title = ? COLLATE NOCASE)
                            ORDER BY m.vote_count DESC LIMIT 8""", (title, title)).fetchall()
    if not rows:  # andra mediatypen som reserv
        rows = conn.execute("""SELECT m.* FROM movies m WHERE (m.title = ? COLLATE NOCASE OR m.original_title = ? COLLATE NOCASE)
                               ORDER BY m.vote_count DESC LIMIT 8""", (title, title)).fetchall()
    if not rows:
        return None
    if year:
        try:
            y = int(year)
            rows = sorted(rows, key=lambda r: abs((r["year"] or y) - y))
        except (TypeError, ValueError):
            pass
    return rows[0]


def _clean_filters(f):
    if not isinstance(f, dict):
        return {}
    out = {}
    for k in ("genres", "themes", "actors", "directors", "languages"):
        v = f.get(k)
        if isinstance(v, str):
            v = [v]
        if isinstance(v, list):
            v = [str(x).strip() for x in v if str(x).strip()][:6]
            if v:
                out[k] = v
    for k in ("year_min", "year_max", "min_rating"):
        v = f.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
    return out


def _in_plex_ids(conn, ids):
    if not ids:
        return set()
    q = ",".join("?" * len(ids))
    return {r[0] for r in conn.execute(f"SELECT DISTINCT tmdb_id FROM plex_items WHERE tmdb_id IN ({q})", list(ids))}


def resolve(data, user_id, card_fn):
    """Bygger filmkorten. card_fn(row) -> dict (movie_card med användarens status)."""
    conn = db.connect()
    media = "tv" if str(data.get("media", "")).lower() == "tv" else "movie"
    rows, seen = [], set()
    for t in (data.get("titles") or [])[:12]:
        if isinstance(t, str):
            t = {"title": t}
        if not isinstance(t, dict):
            continue
        r = _find_title(conn, str(t.get("title") or "").strip(), t.get("year"), media)
        if r and r["id"] not in seen:
            seen.add(r["id"])
            rows.append(r)
    filters = _clean_filters(data.get("filters"))
    if filters and len(rows) < 6:
        params = dict(filters)
        for k, v in list(params.items()):
            if isinstance(v, list):
                params[k] = ",".join(v)
        params.update({"sort_by": "popularity", "page_size": 12, "light": "1"})
        if media == "tv":
            params["media"] = "tv"
        watched = {x[0] for x in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))} if user_id else set()
        try:
            res = search(params, user_id)
            for mv in res.get("movies", []):
                if mv["id"] not in seen and mv["id"] not in watched and len(rows) < 10:
                    r = conn.execute("SELECT * FROM movies WHERE id=?", (mv["id"],)).fetchone()
                    if r:
                        seen.add(r["id"])
                        rows.append(r)
        except Exception as ex:  # noqa: BLE001 – ett trasigt filter ska inte fälla hela svaret
            log.info("Fixer-filter gav fel: %s", ex)
    in_plex = _in_plex_ids(conn, [r["id"] for r in rows])
    cards = []
    for r in rows:
        c = card_fn(r)
        c["in_plex"] = r["id"] in in_plex
        cards.append(c)
    cards.sort(key=lambda c: not c["in_plex"])  # stabil sortering: Plex först, annars modellens ordning
    return cards[:10], (filters or None)


# ------------------------------------------------------------------ historik

def save(user_id, role, content, movies=None, params=None):
    ensure()
    conn = db.connect()
    conn.execute("INSERT INTO fixer_history(user_id, role, content, movies_json, params_json, created_at) VALUES (?,?,?,?,?,?)",
                 (user_id, role, content, json.dumps(movies or []), json.dumps(params) if params else None, int(time.time())))
    conn.execute("""DELETE FROM fixer_history WHERE user_id=? AND id NOT IN
                    (SELECT id FROM fixer_history WHERE user_id=? ORDER BY id DESC LIMIT 200)""", (user_id, user_id))
    conn.commit()


def history(user_id, limit=40):
    ensure()
    rows = db.connect().execute("SELECT * FROM fixer_history WHERE user_id=? ORDER BY id DESC LIMIT ?",
                                (user_id, max(1, min(int(limit), 200)))).fetchall()
    out = []
    for r in reversed(rows):
        out.append({"role": r["role"], "content": r["content"], "movies": db.jl(r["movies_json"]) or [],
                    "search_params": db.jl(r["params_json"]) if r["params_json"] else None, "interpreted_filters": [],
                    "created_at": r["created_at"]})
    return out


def report(user_id, prompt, reply, reason, note):
    ensure()
    conn = db.connect()
    conn.execute("INSERT INTO fixer_reports(user_id, prompt, reply, reason, note, created_at) VALUES (?,?,?,?,?,?)",
                 (user_id, (prompt or "")[:2000], (reply or "")[:4000], (reason or "")[:200], (note or "")[:1000], int(time.time())))
    conn.commit()


# ------------------------------------------------------------------ ett meddelande

def _history_msgs(hist):
    out = []
    for h in (hist or [])[-12:]:
        if not isinstance(h, dict):
            continue
        role = h.get("role")
        content = str(h.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if role == "assistant" and isinstance(h.get("movies"), list) and h["movies"]:
            names = ", ".join(f"{m.get('name') or m.get('title')} ({m.get('year')})" for m in h["movies"][:10] if isinstance(m, dict))
            content += f"\n[Visade filmer: {names}]"
        out.append({"role": role, "content": content[:3000]})
    return out


async def ask(user_id, message, hist, card_fn, ln="standard"):
    ln = lane(ln)
    msgs = [{"role": "system", "content": _system_prompt()}]
    ctx = _user_context(user_id)
    if ctx:
        msgs.append({"role": "system", "content": ctx})
    msgs += _history_msgs(hist)
    msgs.append({"role": "user", "content": message[:2000]})
    data = await _complete(msgs, LANES[ln]["model"])
    _count(user_id, ln)
    reply = str(data.get("reply") or "").strip() or "Här är några förslag."
    movies, params = resolve(data, user_id, card_fn)
    save(user_id, "user", message)
    save(user_id, "assistant", reply, movies, params)
    return {"reply": reply, "movies": movies, "interpreted_filters": [], "search_params": params,
            "search_grounded": True, "engine": ln, **remaining_all(user_id)}

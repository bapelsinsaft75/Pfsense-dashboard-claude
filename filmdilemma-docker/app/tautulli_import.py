"""Engångsimport av Tautullis tittarhistorik till statistiken (watch_history).

Tautulli läses med adressen och API-nyckeln som admin skriver in. Nyckeln sparas aldrig, bara adressen
(för att fylla i rutan nästa gång). Varje uppspelning som Tautulli räknar som sedd blir en rad med
source='tautulli'. Det som Plex-historiken redan har (samma konto och titel inom tre dagar) hoppas över,
så inget räknas dubbelt, och en ny import lägger bara till det som är nytt.
"""
import json
import logging
import re
import time

import httpx

from . import bg, db
from .stats import EPISODE_MS, MOVIE_MS

log = logging.getLogger("tautulli")
PAGE = 1000
SAME_PLAY = 3 * 86400          # samma titel för samma konto inom så här lång tid = samma tittning
URL_RE = re.compile(r"https?://[A-Za-z0-9.\-\[\]:]+(:\d+)?(/[^\s\"'<>?#]*)?")


class TautulliError(Exception):
    pass


_status = {"running": False, "read": 0, "total": 0, "imported": 0, "skipped": 0, "unknown_users": 0, "enriched": 0,
           "error": None, "started": None, "finished": None}


def _saved():
    try:
        return json.loads(db.get_meta("tautulli_import") or "{}")
    except ValueError:
        return {}


def status():
    d = dict(_saved())
    if _status["running"] or _status["started"]:
        d.update(_status)
    d["url"] = db.get_meta("tautulli_url") or ""
    d.setdefault("running", False)
    return d


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _row(r):
    """En Tautulli-rad som en rad i watch_history, eller None om den inte ska med."""
    kind = r.get("media_type")
    if kind not in ("movie", "episode"):
        return None
    try:
        watched = float(r.get("watched_status") or 0)
    except (TypeError, ValueError):
        watched = 0
    if watched < 1:
        return None                       # bara sådant Tautulli räknar som sett, som Plex-historiken
    uid = int(r.get("user_id") or 0)
    rk = str(r.get("rating_key") or "").strip()
    at = int(r.get("stopped") or r.get("date") or r.get("started") or 0)
    if not uid or not rk or not at:
        return None
    secs = r.get("play_duration")
    if secs in (None, ""):
        secs = int(r.get("duration") or 0) - int(r.get("paused_counter") or 0)
    ep = kind == "episode"
    show = str(r.get("grandparent_rating_key") or "").strip() if ep else ""
    dec = str(r.get("transcode_decision") or "").lower()
    dec = {"direct play": "direct", "copy": "copy", "direct stream": "copy", "transcode": "transcode"}.get(dec)
    loc = str(r.get("location") or "").lower()
    try:
        started = int(r.get("started") or 0) or None
    except (TypeError, ValueError):
        started = None
    return {"acct": f"p{uid}", "rk": rk, "kind": kind, "title": str(r.get("title") or "?")[:200],
            "show_key": show or None, "show_title": (r.get("grandparent_title") or None) if ep else None,
            "year": r.get("year"), "at": at, "ms": max(0, int(secs or 0)) * 1000,
            "platform": (str(r.get("platform") or "").strip() or None),
            "player": (str(r.get("player") or "").strip()[:100] or None),
            "decision": dec, "location": loc if loc in ("lan", "wan") else None, "started": started}


async def _fetch(c, url, key, start):
    try:
        r = await c.get(url + "/api/v2", params={"apikey": key, "cmd": "get_history", "start": start,
                                                 "length": PAGE, "order_column": "date", "order_dir": "desc",
                                                 "grouping": 1})
    except httpx.HTTPError as e:
        raise TautulliError("Tautulli svarar inte på den adressen (%s)." % type(e).__name__) from e
    if r.status_code in (401, 403):
        raise TautulliError("Tautulli godtog inte API-nyckeln.")
    try:
        resp = r.json().get("response") or {}
    except ValueError as e:
        raise TautulliError("Adressen svarar men det verkar inte vara Tautulli.") from e
    if resp.get("result") != "success":
        msg = str(resp.get("message") or "")
        if "api" in msg.lower() and "key" in msg.lower():
            raise TautulliError("Tautulli godtog inte API-nyckeln.")
        raise TautulliError("Tautulli svarade med ett fel: %s" % msg[:200])
    data = resp.get("data") or {}
    return data.get("data") or [], int(data.get("recordsFiltered") or data.get("recordsTotal") or 0)


def _lookup(conn):
    """Plex-titlar: titel-id -> tmdb, samt (namn, år) -> tmdb för titlar som fått nya id i Plex."""
    by_rk, by_name, show_name = {}, {}, {}
    for r in conn.execute("SELECT rating_key, type, title, year, tmdb_id FROM plex_items WHERE tmdb_id IS NOT NULL"):
        by_rk[r["rating_key"]] = r["tmdb_id"]
        if r["type"] == "movie":
            by_name.setdefault((_norm(r["title"]), r["year"]), r["tmdb_id"])
        else:
            show_name.setdefault(_norm(r["title"]), r["tmdb_id"])
    return by_rk, by_name, show_name


def _existing(conn):
    """Det som redan finns: (konto, titel-id) och (konto, namn) -> tider."""
    by_rk, by_name = {}, {}
    for r in conn.execute("SELECT acct, rating_key, kind, title, show_title, viewed_at FROM watch_history"):
        by_rk.setdefault((r["acct"], r["rating_key"]), []).append(r["viewed_at"])
        by_name.setdefault((r["acct"], _norm(r["show_title"]) + "|" + _norm(r["title"])), []).append(r["viewed_at"])
    return by_rk, by_name


def _near(times, at):
    return any(abs(t - at) <= SAME_PLAY for t in times or ())


async def _run(url, key):
    conn = db.connect()
    lid_rk, lid_movie, lid_show = _lookup(conn)
    have_rk, have_name = _existing(conn)
    known = {f"p{r[0]}" for r in conn.execute("SELECT plex_id FROM users WHERE plex_id IS NOT NULL")}
    unknown = set()
    start = 0
    async with httpx.AsyncClient(timeout=60, follow_redirects=False) as c:
        while True:
            rows, total = await _fetch(c, url, key, start)
            _status["total"] = max(total, _status["read"] + len(rows))
            data, fill = [], []
            for r in rows:
                _status["read"] += 1
                p = _row(r)
                if not p:
                    _status["skipped"] += 1
                    continue
                name = _norm(p["show_title"]) + "|" + _norm(p["title"])
                if _near(have_rk.get((p["acct"], p["rk"])), p["at"]) or \
                        _near(have_name.get((p["acct"], name)), p["at"]):
                    _status["skipped"] += 1
                    if p["platform"] or p["decision"]:
                        fill.append((p["platform"], p["player"], p["decision"], p["location"], p["started"],
                                     p["acct"], p["rk"], p["at"] - SAME_PLAY, p["at"] + SAME_PLAY))
                    continue
                if p["kind"] == "episode":
                    lid = lid_rk.get(p["show_key"]) or lid_show.get(_norm(p["show_title"]))
                else:
                    try:
                        year = int(p["year"]) if p["year"] else None
                    except (TypeError, ValueError):
                        year = None
                    lid = lid_rk.get(p["rk"]) or lid_movie.get((_norm(p["title"]), year))
                if p["acct"] not in known:
                    unknown.add(p["acct"])
                have_rk.setdefault((p["acct"], p["rk"]), []).append(p["at"])
                have_name.setdefault((p["acct"], name), []).append(p["at"])
                data.append((p["acct"], p["rk"], p["kind"], p["title"], p["show_key"], p["show_title"], lid,
                             p["at"], p["ms"] or (EPISODE_MS if p["kind"] == "episode" else MOVIE_MS),
                             p["platform"], p["player"], p["decision"], p["location"], p["started"]))
            if data:
                with conn:
                    before = conn.total_changes
                    conn.executemany("""INSERT OR IGNORE INTO watch_history(acct, rating_key, kind, title, show_key,
                        show_title, lid, viewed_at, duration_ms, platform, player, decision, location, started_at,
                        source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'tautulli')""", data)
                    added = conn.total_changes - before
                _status["imported"] += added
                _status["skipped"] += len(data) - added
            if fill:
                # Tittningar som redan fanns (från Plex eller en tidigare import) får plattform och strömtyp
                with conn:
                    before = conn.total_changes
                    conn.executemany("""UPDATE watch_history SET platform=COALESCE(platform, ?),
                        player=COALESCE(player, ?), decision=COALESCE(decision, ?), location=COALESCE(location, ?),
                        started_at=COALESCE(started_at, ?)
                        WHERE acct=? AND rating_key=? AND viewed_at BETWEEN ? AND ? AND platform IS NULL""", fill)
                    _status["enriched"] = _status.get("enriched", 0) + conn.total_changes - before
            _status["unknown_users"] = len(unknown)
            if len(rows) < PAGE:
                break
            start += PAGE


def start(url, key):
    url = str(url or "").strip().rstrip("/")
    key = str(key or "").strip()
    if not URL_RE.fullmatch(url):
        raise TautulliError("Skriv Tautullis adress, till exempel http://192.168.1.10:8181.")
    if not re.fullmatch(r"[A-Za-z0-9]{16,64}", key):
        raise TautulliError("API-nyckeln ser inte rätt ut. Den finns i Tautulli under Settings → Web Interface.")
    if _status["running"]:
        raise TautulliError("En import håller redan på.")
    db.set_meta("tautulli_url", url)
    _status.update(running=True, read=0, total=0, imported=0, skipped=0, unknown_users=0, enriched=0, error=None,
                   started=int(time.time()), finished=None)

    async def run():
        try:
            await bg.run_isolated(_run, url, key)
        except TautulliError as ex:
            _status["error"] = str(ex)
        except Exception as ex:  # noqa: BLE001
            log.exception("Tautulli-importen misslyckades")
            _status["error"] = "Importen misslyckades: %s" % type(ex).__name__
        finally:
            _status.update(running=False, finished=int(time.time()))
            keep = {k: _status.get(k) for k in ("read", "total", "imported", "skipped", "unknown_users", "enriched",
                                                "error", "started", "finished")}
            db.set_meta("tautulli_import", json.dumps(keep))
            log.info("Tautulli-import: %d tillagda, %d hoppade över%s", _status["imported"], _status["skipped"],
                     (" – " + _status["error"]) if _status["error"] else "")
    bg.spawn(run())

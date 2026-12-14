"""Pågående uppspelningar i Plex: "Tittar just nu" i statistiken, och insamling av plattform, spelare
och strömtyp (direktuppspelning / direktström / omkodning) som Plex-historiken inte sparar.

Varje minut (ACTIVITY_POLL_SECONDS) läses /status/sessions på alla Plex-servrar. Varje uppspelning sparas
i stream_sessions, och antalet samtidiga strömmar i stream_samples. När Plex-historiken sedan synkas
får tittningen plattform, spelare och strömtyp från den uppspelning den hör till (enrich).
"""
import asyncio
import logging
import time

import httpx

from . import config, db, plex

log = logging.getLogger("activity")
_cache = {"at": 0, "sessions": [], "error": None}
_lock = asyncio.Lock()
DECISIONS = ("direct", "copy", "transcode")


def _res(v):
    v = str(v or "").lower()
    if not v:
        return None
    if v in ("4k", "2160"):
        return "4K"
    if v.isdigit():
        return v + "p"
    return v.upper() if v in ("sd", "hd") else v


def _height_res(h):
    try:
        h = int(h)
    except (TypeError, ValueError):
        return None
    for lim, name in ((2000, "4K"), (1000, "1080p"), (700, "720p"), (540, "576p"), (470, "480p")):
        if h >= lim:
            return name
    return "SD"


def _decision(it):
    ts = it.get("TranscodeSession") or {}
    if isinstance(ts, list):
        ts = ts[0] if ts else {}
    v, a = str(ts.get("videoDecision") or ""), str(ts.get("audioDecision") or "")
    if not ts:
        return "direct", ts
    if "transcode" in (v, a):
        return "transcode", ts
    return "copy", ts


def _parse(it, srv, owner, known_thumbs):
    kind = it.get("type")
    if kind not in ("movie", "episode"):
        return None
    user = it.get("User") or {}
    player = it.get("Player") or {}
    sess = it.get("Session") or {}
    try:
        uid = int(user.get("id") or 0)
    except (TypeError, ValueError):
        uid = 0
    pid = owner if uid == 1 else uid
    raw = str(it.get("ratingKey") or "")
    if not pid or not raw:
        return None
    ep = kind == "episode"
    rk = srv.key(raw)
    show = srv.key(str(it.get("grandparentRatingKey"))) if ep and it.get("grandparentRatingKey") else None
    dec, ts = _decision(it)
    media = (it.get("Media") or [{}])[0] or {}
    src = _res(media.get("videoResolution"))
    stream = _height_res(ts.get("height")) if dec == "transcode" and ts.get("height") else src
    local = player.get("local")
    loc = sess.get("location") or ("lan" if local in (True, 1, "1") else "wan" if local in (False, 0, "0") else None)
    sid = str(sess.get("id") or it.get("sessionKey") or "")
    thumb_key = show or rk
    title = it.get("title") or "?"
    if ep:
        s, e = it.get("parentIndex"), it.get("index")
        code = (f"S{int(s):02d}E{int(e):02d}" if str(s).isdigit() and str(e).isdigit() else "")
    else:
        code = ""
    return {
        "id": f"{srv.prefix}{sid}:{raw}", "acct": f"p{pid}", "user_name": user.get("title") or "?",
        "rating_key": rk, "show_key": show, "kind": kind, "title": title[:200],
        "show_title": (it.get("grandparentTitle") or None) if ep else None, "code": code,
        "year": it.get("year"), "platform": player.get("platform") or player.get("product") or None,
        "player": player.get("title") or None, "product": player.get("product") or None,
        "state": player.get("state") or "playing", "decision": dec, "src_res": src, "stream_res": stream,
        "video_codec": (media.get("videoCodec") or "").upper() or None,
        "audio": " ".join(x for x in ((media.get("audioCodec") or "").upper(),
                                      str(media.get("audioChannels") or "") and f"{media.get('audioChannels')} kan.")
                          if x) or None,
        "bandwidth": int(sess.get("bandwidth") or 0) or None, "location": loc,
        "view_offset": int(it.get("viewOffset") or 0), "duration": int(it.get("duration") or 0),
        "thumb": f"/api/local/plex/thumb/{thumb_key}" if thumb_key in known_thumbs else None,
        "server": srv.name,
    }


async def fetch():
    """Läser pågående uppspelningar från alla Plex-servrar."""
    from .stats import _owner_plex_id
    out = []
    if not plex.configured():
        return out
    conn = db.connect()
    known = {r[0] for r in conn.execute("SELECT rating_key FROM plex_items WHERE thumb IS NOT NULL")}
    async with plex._lan_client() as c:
        for srv in plex.servers():
            try:
                owner = await _owner_plex_id(c, srv)
                r = await c.get(f"{srv.url}/status/sessions", headers=plex._headers(srv.token))
                r.raise_for_status()
                items = r.json().get("MediaContainer", {}).get("Metadata", []) or []
            except (httpx.HTTPError, ValueError, KeyError) as e:
                log.debug("Pågående uppspelningar: %s svarade inte: %s", srv.name, e)
                continue
            for it in items:
                p = _parse(it, srv, owner, known)
                if p:
                    out.append(p)
    return out


def record(sessions, now=None):
    """Sparar avläsningen: varje uppspelning (start/senast sedd) och antalet samtidiga strömmar."""
    now = int(now or time.time())
    conn = db.connect()
    with conn:
        for s in sessions:
            conn.execute("""INSERT INTO stream_sessions(id, acct, user_name, rating_key, show_key, kind, title,
                show_title, started, last_seen, platform, player, product, decision, src_res, stream_res, bandwidth,
                location, view_offset, duration) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen, view_offset=excluded.view_offset,
                  bandwidth=COALESCE(excluded.bandwidth, bandwidth),
                  decision=CASE WHEN excluded.decision='transcode' OR decision IS NULL THEN excluded.decision
                                ELSE decision END,
                  stream_res=COALESCE(excluded.stream_res, stream_res)""",
                         (s["id"], s["acct"], s["user_name"], s["rating_key"], s["show_key"], s["kind"], s["title"],
                          s["show_title"], now, now, s["platform"], s["player"], s["product"], s["decision"],
                          s["src_res"], s["stream_res"], s["bandwidth"], s["location"], s["view_offset"],
                          s["duration"]))
        if sessions:
            conn.execute("INSERT OR REPLACE INTO stream_samples(at, streams, transcodes) VALUES(?,?,?)",
                         (now, len(sessions), sum(1 for s in sessions if s["decision"] == "transcode")))


def enrich(conn=None):
    """Ger tittningar i historiken plattform, spelare och strömtyp från uppspelningen de hör till."""
    conn = conn or db.connect()
    rows = conn.execute("""SELECT w.rowid AS rid, s.platform, s.player, s.decision, s.started, s.location
        FROM watch_history w JOIN stream_sessions s ON s.acct=w.acct AND s.rating_key=w.rating_key
        WHERE w.platform IS NULL AND w.viewed_at BETWEEN s.started - 60 AND s.last_seen + 21600
        ORDER BY s.last_seen""").fetchall()
    if not rows:
        return 0
    with conn:
        conn.executemany("""UPDATE watch_history SET platform=?, player=?, decision=?, location=?,
                            started_at=COALESCE(started_at, ?) WHERE rowid=? AND platform IS NULL""",
                         [(r["platform"], r["player"], r["decision"], r["location"], r["started"], r["rid"])
                          for r in rows])
    return len(rows)


async def current(max_age=15):
    """Pågående uppspelningar (högst max_age sekunder gamla)."""
    async with _lock:
        if time.time() - _cache["at"] > max_age:
            try:
                _cache["sessions"] = await fetch()
                _cache["error"] = None
            except Exception as e:  # noqa: BLE001
                _cache["error"] = str(e)
            _cache["at"] = time.time()
        return list(_cache["sessions"])


async def loop():
    """Läser pågående uppspelningar varje minut och sparar dem till statistiken."""
    every = config.ACTIVITY_POLL_SECONDS
    if every <= 0:
        return
    every = max(15, every)
    await asyncio.sleep(20)
    while True:
        try:
            sessions = await fetch()
            _cache.update(at=time.time(), sessions=sessions, error=None)
            await asyncio.to_thread(record, sessions)
            # Gammal insamling som inte behövs längre (avläsningar äldre än två år)
            if int(time.time()) % 86400 < every:
                conn = db.connect()
                with conn:
                    conn.execute("DELETE FROM stream_samples WHERE at < ?", (int(time.time()) - 730 * 86400,))
        except Exception as e:  # noqa: BLE001
            log.info("Avläsning av pågående uppspelningar misslyckades: %s", e)
        await asyncio.sleep(every)

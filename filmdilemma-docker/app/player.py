"""Uppspelning direkt på sidan: strömmar från din Plex-server (HLS via Plex universella omkodare).

Webbläsaren pratar bara med den här servern, som skickar vidare spellistor och videosegment från Plex.
Plex-adressen och Plex-token syns aldrig i webbläsaren. Uppspelningen görs med tittarens egen
Plex-behörighet, och tittad tid rapporteras till Plex (fortsätt där du slutade, markeras som sedd).
"""
import logging
import secrets
import time
import urllib.parse

import httpx

from . import config, plex

log = logging.getLogger("player")

PRODUCT = "Filmforslag"   # HTTP-huvuden måste vara ASCII
SESSIONS = {}          # sid -> {...}
SESSION_TTL = 6 * 3600
MAX_BITRATE = int(config.env("PLAY_MAX_BITRATE", "12000") or 12000)        # kbit/s
MAX_RESOLUTION = config.env("PLAY_MAX_RESOLUTION", "1920x1080") or "1920x1080"

# Säger till Plex vad webbläsaren klarar: H.264/HEVC-video och AAC/MP3-ljud i HLS
CLIENT_PROFILE = "+".join([
    "add-transcode-target(type=videoProfile&context=streaming&protocol=hls&container=mpegts"
    "&videoCodec=h264&audioCodec=aac,mp3&replace=true)",
    "add-transcode-target-audio-codec(type=videoProfile&context=streaming&protocol=hls&audioCodec=aac)",
    "add-direct-play-profile(type=videoProfile&container=mp4&videoCodec=h264&audioCodec=aac,mp3)",
])


def _headers(token, sid):
    return {
        "Accept": "application/json",
        "X-Plex-Token": token,
        "X-Plex-Product": PRODUCT,
        "X-Plex-Version": "1.0",
        "X-Plex-Client-Identifier": f"{config.plex_client_id()}-{sid[:8]}",
        "X-Plex-Platform": "Chrome",
        "X-Plex-Platform-Version": "120.0",
        "X-Plex-Device": "Browser",
        "X-Plex-Device-Name": PRODUCT,
        "X-Plex-Session-Identifier": sid,
        "X-Plex-Client-Profile-Extra": CLIENT_PROFILE,
    }


def _cleanup():
    now = time.time()
    for sid in [s for s, v in SESSIONS.items() if now - v["touched"] > SESSION_TTL]:
        SESSIONS.pop(sid, None)


async def _pick_item(c, token, rating_key):
    """Film/avsnitt att spela. För en serie: avsnittet som är påbörjat, annars nästa osedda (annars första)."""
    r = await c.get(f"{config.PLEX_URL}/library/metadata/{rating_key}", headers={"Accept": "application/json",
                                                                               "X-Plex-Token": token})
    if r.status_code in (401, 403):
        raise plex.PlexError("Du har inte tillgång till den här titeln.")
    if r.status_code == 404:
        raise plex.PlexError("Titeln finns inte i Plex.")
    r.raise_for_status()
    meta = (r.json()["MediaContainer"].get("Metadata") or [None])[0]
    if not meta:
        raise plex.PlexError("Titeln finns inte i Plex.")
    if meta.get("type") in ("show", "season"):
        r = await c.get(f"{config.PLEX_URL}/library/metadata/{rating_key}/allLeaves",
                        headers={"Accept": "application/json", "X-Plex-Token": token})
        r.raise_for_status()
        eps = r.json()["MediaContainer"].get("Metadata") or []
        if not eps:
            raise plex.PlexError("Serien har inga avsnitt i Plex.")
        ep = next((e for e in eps if e.get("viewOffset")), None) \
            or next((e for e in eps if not e.get("viewCount")), None) or eps[0]
        meta = ep
    if meta.get("type") not in ("movie", "episode"):
        raise plex.PlexError("Det här går inte att spela upp.")
    return meta


async def start(user_row, rating_key, from_start=False):
    """Startar en uppspelning och returnerar adressen till spellistan (via den här servern)."""
    _cleanup()
    if not config.PLEX_URL:
        raise plex.PlexError("Plex-servern är inte konfigurerad.")
    token = user_row["server_token"] or config.PLEX_TOKEN
    sid = secrets.token_hex(16)
    async with plex._lan_client() as c:
        meta = await _pick_item(c, token, rating_key)
    rk = str(meta["ratingKey"])
    duration = int(meta.get("duration") or 0)
    offset = 0 if from_start else int(meta.get("viewOffset") or 0)
    if duration and offset > duration * 0.95:
        offset = 0
    params = {
        "path": f"/library/metadata/{rk}", "mediaIndex": "0", "partIndex": "0", "protocol": "hls",
        "fastSeek": "1", "directPlay": "0", "directStream": "1", "directStreamAudio": "1",
        "videoQuality": "100", "maxVideoBitrate": str(MAX_BITRATE), "videoResolution": MAX_RESOLUTION,
        "subtitleSize": "100", "audioBoost": "100", "subtitles": "burn", "copyts": "0",
        "offset": str(offset // 1000), "session": sid, "location": "lan", "hasMDE": "1",
    }
    SESSIONS[sid] = {
        "user_id": user_row["id"], "token": token, "rating_key": rk, "duration": duration,
        "params": params, "touched": time.time(), "last_report": 0, "state": "playing",
    }
    title = meta.get("title")
    if meta.get("type") == "episode":
        s, e = meta.get("parentIndex"), meta.get("index")
        code = f"S{int(s):02d}E{int(e):02d} · " if s is not None and e is not None else ""
        title = f"{meta.get('grandparentTitle')} – {code}{meta.get('title')}"
    return {
        "session": sid,
        "url": f"/api/local/play/s/{sid}/start.m3u8",
        "title": title,
        "type": meta.get("type"),
        "rating_key": rk,
        "duration": duration,
        "offset": offset,
        "plex_url": config.plex_web_url(rk),
    }


def get_session(sid, user_id):
    s = SESSIONS.get(sid)
    if not s or s["user_id"] != user_id:
        return None
    s["touched"] = time.time()
    return s


def upstream_url(session, path, query):
    """Adress hos Plex för en spellista/ett segment. start.m3u8 får startparametrarna."""
    base = f"{config.PLEX_URL}/video/:/transcode/universal/{path}"
    if path == "start.m3u8":
        q = dict(session["params"])
        return base + "?" + urllib.parse.urlencode(q)
    return base + ("?" + query if query else "")


async def timeline(session, sid, state, time_ms):
    """Rapporterar uppspelningsläget till Plex (fortsätt där du slutade, sedd-markering)."""
    params = {"ratingKey": session["rating_key"], "key": f"/library/metadata/{session['rating_key']}",
              "state": state, "time": str(int(time_ms)), "duration": str(session["duration"] or 0),
              "hasMDE": "1"}
    try:
        async with plex._lan_client() as c:
            await c.get(f"{config.PLEX_URL}/:/timeline", params=params, headers=_headers(session["token"], sid))
            # Nära slutet: markera som sedd direkt
            if session["duration"] and time_ms >= session["duration"] * 0.9 and state == "stopped":
                await c.get(f"{config.PLEX_URL}/:/scrobble", params={"identifier": "com.plexapp.plugins.library",
                                                                     "key": session["rating_key"]},
                            headers=_headers(session["token"], sid))
    except httpx.HTTPError as e:
        log.info("Tidslinje till Plex misslyckades: %s", e)


async def stop(session, sid):
    try:
        async with plex._lan_client() as c:
            await c.get(f"{config.PLEX_URL}/video/:/transcode/universal/stop", params={"session": sid},
                        headers=_headers(session["token"], sid))
    except httpx.HTTPError:
        pass
    SESSIONS.pop(sid, None)

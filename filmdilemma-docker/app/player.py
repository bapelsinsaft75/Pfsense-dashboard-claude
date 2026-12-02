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

from . import accounts, config, plex

log = logging.getLogger("player")

PRODUCT = "Filmkvall"   # HTTP-huvuden måste vara ASCII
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


async def _pick_item(c, token, rating_key, local_uid=None):
    """Film/avsnitt att spela. För en serie: avsnittet som är påbörjat, annars nästa osedda (annars första).
    local_uid: e-postkonto – använd kontots egen historik i stället för Plex."""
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
        if local_uid:
            for e in eps:
                accounts.overlay(local_uid, e)
        ep = next((e for e in eps if e.get("viewOffset")), None) \
            or next((e for e in eps if not e.get("viewCount")), None) or eps[0]
        meta = {**ep, "librarySectionID": ep.get("librarySectionID") or meta.get("librarySectionID")}
    if meta.get("type") not in ("movie", "episode"):
        raise plex.PlexError("Det här går inte att spela upp.")
    return meta


def _part(meta):
    media = (meta.get("Media") or [{}])[0]
    return (media.get("Part") or [{}])[0]


def _subtitles(part):
    """Undertextspåren som Plex har för filen (inbäddade och externa)."""
    out = []
    for st in part.get("Stream") or []:
        if st.get("streamType") != 3:
            continue
        label = st.get("extendedDisplayTitle") or st.get("displayTitle") or st.get("language") or "Okänt språk"
        out.append({"id": st.get("id"), "label": label, "language": st.get("languageCode") or st.get("language"),
                    "codec": st.get("codec"), "forced": bool(st.get("forced")), "selected": bool(st.get("selected"))})
    return out


def _audio(part):
    """Ljudspåren som Plex har för filen."""
    out = []
    for st in part.get("Stream") or []:
        if st.get("streamType") != 2:
            continue
        label = st.get("extendedDisplayTitle") or st.get("displayTitle") or st.get("language") or "Ljudspår"
        out.append({"id": st.get("id"), "label": label, "language": st.get("languageCode") or st.get("language"),
                    "codec": st.get("codec"), "channels": st.get("channels"), "selected": bool(st.get("selected"))})
    if out and not any(a["selected"] for a in out):
        out[0]["selected"] = True
    return out


async def _full_meta(c, token, rk):
    r = await c.get(f"{config.PLEX_URL}/library/metadata/{rk}", headers={"Accept": "application/json",
                                                                       "X-Plex-Token": token})
    if r.status_code != 200:
        return {}
    return (r.json()["MediaContainer"].get("Metadata") or [{}])[0]


async def _select_streams(c, token, part_id, **ids):
    """Väljer ljud/undertext i Plex för den här användaren (subtitleStreamID 0 = av), som Plex egna appar gör."""
    r = await c.put(f"{config.PLEX_URL}/library/parts/{part_id}",
                    params={**{k: str(int(v)) for k, v in ids.items()}, "allParts": "1"},
                    headers={"Accept": "application/json", "X-Plex-Token": token})
    if r.status_code >= 400:
        log.info("Kunde inte välja spår i Plex: %s", r.status_code)


async def start(user_row, rating_key, from_start=False, subtitle=None, at=None, audio=None, allowed_sections=None,
                plex_shared=None):
    """Startar en uppspelning och returnerar adressen till spellistan (via den här servern).

    subtitle: undertextspårets id från Plex (0 = av, None = behåll Plex val).
    at: starta på denna tid i ms (används när man byter undertext mitt i filmen).
    """
    _cleanup()
    if not config.PLEX_URL:
        raise plex.PlexError("Plex-servern är inte konfigurerad.")
    token = user_row["server_token"] or config.PLEX_TOKEN
    local = accounts.is_local(user_row)
    sid = secrets.token_hex(16)
    restore = {}
    show_info = {}
    async with plex._lan_client() as c:
        if not local and plex_shared is not None:
            # Plex-konto med bibliotek på sidan: delat i Plex -> egen token, annars serverns token och historik här
            probe = await _full_meta(c, config.PLEX_TOKEN, rating_key)
            sec = accounts.section_of(probe) if probe else ""
            if allowed_sections is not None and sec not in allowed_sections:
                raise plex.PlexError("Du har inte tillgång till den här titeln.")
            if sec not in plex_shared:
                local, token = True, config.PLEX_TOKEN
                allowed_sections = None            # redan kontrollerat ovan
        meta = await _pick_item(c, token, rating_key, user_row["id"] if local else None)
        rk = str(meta["ratingKey"])
        if not _part(meta).get("Stream"):        # listor saknar spåren; hämta hela posten
            meta = {**meta, **(await _full_meta(c, token, rk))}
        if local:
            # E-postkonton spelar med serverns behörighet: bara bibliotek som administratören gett kontot
            if allowed_sections is not None and accounts.section_of(meta) not in allowed_sections:
                raise plex.PlexError("Du har inte tillgång till den här titeln.")
            accounts.overlay(user_row["id"], meta)
            if meta.get("type") == "episode" and meta.get("grandparentRatingKey"):
                show = await _full_meta(c, token, meta["grandparentRatingKey"])
                show_info = {"show_key": str(meta["grandparentRatingKey"]),
                             "season_key": str(meta.get("parentRatingKey") or ""), "show_total": show.get("leafCount")}
        part = _part(meta)
        subs, audios = _subtitles(part), _audio(part)
        change = {}
        if subtitle is not None and part.get("id"):
            sub_id = int(subtitle)
            if sub_id == 0 or any(s["id"] == sub_id for s in subs):
                change["subtitleStreamID"] = sub_id
                for s in subs:
                    s["selected"] = s["id"] == sub_id
        if audio is not None and part.get("id") and any(a["id"] == int(audio) for a in audios):
            change["audioStreamID"] = int(audio)
            for a in audios:
                a["selected"] = a["id"] == int(audio)
        if change:
            if local:
                # Valet gäller bara den här uppspelningen: serverkontots egna val i Plex återställs direkt efter start
                old_sub = next((x["id"] for x in _subtitles(part) if x["selected"]), 0)
                old_aud = next((x["id"] for x in _audio(part) if x["selected"]), None)
                restore = {"subtitleStreamID": old_sub}
                if old_aud:
                    restore["audioStreamID"] = old_aud
            await _select_streams(c, token, part["id"], **change)
    duration = int(meta.get("duration") or 0)
    if at is not None:
        offset = max(0, int(at))
    else:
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
    for k, v in change.items():
        params[k] = str(v)
    SESSIONS[sid] = {
        "user_id": user_row["id"], "token": token, "rating_key": rk, "duration": duration,
        "params": params, "touched": time.time(), "last_report": 0, "state": "playing",
        "local": local, "show_info": show_info, "restore": restore, "part_id": part.get("id"),
    }
    title = meta.get("title")
    if meta.get("type") == "episode":
        s, e = meta.get("parentIndex"), meta.get("index")
        code = f"S{int(s):02d}E{int(e):02d} · " if s is not None and e is not None else ""
        title = f"{meta.get('grandparentTitle')} – {code}{meta.get('title')}"
    SESSIONS[sid].update(title=title, year=meta.get("year"), pos=offset, started=time.time())
    return {
        "session": sid,
        "url": f"/api/local/play/s/{sid}/start.m3u8",
        "title": title,
        "type": meta.get("type"),
        "rating_key": rk,
        "duration": duration,
        "offset": offset,
        "subtitles": subs,
        "audio": audios,
        "plex_url": None if local else config.plex_web_url(rk),
    }


def now_playing():
    """Pågående uppspelningar (för administratörens översikt). Räknas som avbruten efter 3 min utan anrop."""
    _cleanup()
    now = time.time()
    return [{"user_id": v["user_id"], "title": v.get("title"), "year": v.get("year"), "state": v.get("state"),
             "pos": v.get("pos") or 0, "duration": v.get("duration") or 0, "started": int(v.get("started") or 0)}
            for v in SESSIONS.values() if now - v["touched"] < 180]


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


async def restore_selection(session):
    """E-postkonton: lägg tillbaka serverkontots ljud/undertextval i Plex när omkodningen har startat."""
    ids, session["restore"] = session.get("restore") or {}, {}
    if not ids or not session.get("part_id"):
        return
    try:
        async with plex._lan_client() as c:
            await _select_streams(c, session["token"], session["part_id"], **ids)
    except httpx.HTTPError:
        pass


async def timeline(session, sid, state, time_ms):
    """Rapporterar uppspelningsläget till Plex (fortsätt där du slutade, sedd-markering)."""
    session["state"], session["pos"] = state, time_ms
    if session.get("local"):
        # E-postkonto: historiken sparas här, inte på serverkontot i Plex
        if state in ("paused", "stopped") or time.time() - session.get("last_report", 0) > 25:
            session["last_report"] = time.time()
            accounts.save_progress(session["user_id"], {"rating_key": session["rating_key"],
                                                        "duration": session["duration"], **session["show_info"]},
                                   time_ms, False)
        return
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

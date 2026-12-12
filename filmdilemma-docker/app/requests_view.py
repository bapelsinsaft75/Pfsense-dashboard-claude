"""Requests-sidan: önskningar steg för steg (Begärd → Godkänd → Hittad → Laddas ner → Klar → I Plex).

Med Seerr konfigurerat hämtas önskningarna direkt från Seerr, så även sådant som önskats inne i Seerr syns.
Vanliga användare ser bara sina egna önskningar. Admin (Plex-serverns ägare) ser allas.
"""
import time

import httpx

from . import accounts, arr, config, db, plex, tmdb_import
from .serializers import poster_url

_cache = {}          # (user_id, show_all) -> (tid, data)
_titles = {}         # (media, tmdb_id) -> {title, year, poster_path}

SEERR_REQ = {1: "pending", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}


def _local_id(media, tmdb_id):
    return db.TV_OFFSET + tmdb_id if media == "tv" else tmdb_id


async def _title(media, tmdb_id):
    """Titel och affisch: från databasen, annars direkt från TMDB (cachas)."""
    row = db.connect().execute("SELECT title, original_title, year, poster_path FROM movies WHERE id=?",
                               (_local_id(media, tmdb_id),)).fetchone()
    if row:
        return {"title": row["title"], "original_title": row["original_title"], "year": row["year"],
                "poster_path": row["poster_path"], "in_db": True}
    key = (media, tmdb_id)
    if key in _titles:
        return _titles[key]
    out = {"title": f"TMDB {tmdb_id}", "year": None, "poster_path": None, "in_db": False}
    if tmdb_import.configured():
        t = tmdb_import.Tmdb()
        try:
            d = await t.get(f"/{media}/{tmdb_id}", language=tmdb_import.LANGUAGE)
            if d:
                date = d.get("release_date") or d.get("first_air_date") or ""
                out = {"title": d.get("title") or d.get("name") or out["title"],
                       "year": int(date[:4]) if date[:4].isdigit() else None,
                       "poster_path": d.get("poster_path"), "in_db": False}
        finally:
            await t.close()
    _titles[key] = out
    return out


# ---------- qBittorrent (valfritt) ----------

_qbit = {}           # id -> {"sid", "at", "torrents", "fail_at"}

QBIT_STATES = {
    "downloading": "Laddar ner", "forcedDL": "Laddar ner", "metaDL": "Hämtar information om torrenten",
    "forcedMetaDL": "Hämtar information om torrenten", "stalledDL": "Står still, inga källor just nu",
    "pausedDL": "Pausad", "stoppedDL": "Pausad", "queuedDL": "I kö i qBittorrent",
    "checkingDL": "Kontrollerar filerna", "checkingResumeData": "Kontrollerar filerna", "allocating": "Förbereder disken",
    "moving": "Flyttar filerna", "error": "Fel i qBittorrent", "missingFiles": "Filer saknas",
    "uploading": "Klar", "stalledUP": "Klar", "pausedUP": "Klar", "stoppedUP": "Klar", "queuedUP": "Klar",
    "forcedUP": "Klar", "checkingUP": "Klar",
}


async def _qbit_one(q):
    """Torrents i en qBittorrent (hash -> info), cachas i 10 s. Vid fel: senaste kända listan."""
    st = _qbit.setdefault(q["id"], {"sid": None, "at": 0, "torrents": {}, "fail_at": 0})
    now = time.time()
    if now - st["at"] < 10 or now - st["fail_at"] < 60:
        return st["torrents"]
    url = q["url"]
    try:
        async with plex.lan_client(8) as c:
            if q["username"] and not st["sid"]:
                from . import conncheck
                ok, sid, _why = await conncheck.qbit_login(c, q)
                st["sid"] = (sid or {}) if ok else None
            r = await c.get(f"{url}/api/v2/torrents/info", cookies=st["sid"] or {}, headers={"Referer": url})
            if r.status_code == 403:                  # sessionen har gått ut: logga in igen nästa gång
                st["sid"] = None
                raise httpx.HTTPError("qBittorrent nekade (403)")
            r.raise_for_status()
            from . import conncheck as _cc
            name = _cc.qbit_name(q)
            st["torrents"] = {t["hash"].lower(): {**t, "_client": name} for t in r.json() if t.get("hash")}
            st["at"] = now
    except (httpx.HTTPError, ValueError) as ex:
        st["fail_at"] = now
        import logging
        logging.getLogger("requests").info("%s: %s", q["name"], ex)
    return st["torrents"]


async def _qbit_torrents():
    """Torrents från alla inställda qBittorrent (hash -> info med "_client" = vilken). Tomt om ingen är inställd."""
    import asyncio
    qs = [q for q in config.QBITTORRENTS if q["url"]]
    if not qs:
        return {}
    merged = {}
    for part in await asyncio.gather(*(_qbit_one(q) for q in qs)):
        merged.update(part)
    return merged


def _fmt_eta(seconds):
    if seconds is None or seconds < 0 or seconds >= 8640000:
        return None
    h, rest = divmod(int(seconds), 3600)
    m = rest // 60
    if h >= 24:
        return f"{h // 24} d {h % 24} h"
    return f"{h} h {m} min" if h else f"{max(m, 1)} min"


def _fmt_speed(bps):
    if not bps:
        return None
    mb = bps / 1_000_000
    return f"{mb:.1f} MB/s".replace(".", ",") if mb >= 1 else f"{bps / 1000:.0f} kB/s"


def _parse_timeleft(s):
    """Seerr/Radarr anger tid kvar som "hh:mm:ss" (ibland "d.hh:mm:ss")."""
    if not s or not isinstance(s, str):
        return None
    days = 0
    if "." in s.split(":")[0]:
        d, s = s.split(".", 1)
        days = int(d) if d.isdigit() else 0
    parts = [int(p) for p in s.split(":") if p.isdigit()]
    if len(parts) != 3:
        return None
    return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def _download_info(downloads, torrents):
    """Sammanställer nedladdningen: procent, hastighet, tid kvar, källor och läge (helst direkt från qBittorrent)."""
    if not downloads:
        return None
    size = sum(d.get("size") or 0 for d in downloads)
    left = sum(d.get("sizeLeft") or 0 for d in downloads)
    pct = round(100 * (size - left) / size) if size else None
    info = {"pct": pct, "speed": None, "eta": None, "seeds": None, "state": None, "source": "seerr", "client": None}
    hits = [torrents.get(str(d.get("downloadId") or "").lower()) for d in downloads]
    hits = [h for h in hits if h]
    if hits:
        total = sum(h.get("size") or 0 for h in hits)
        done = sum((h.get("size") or 0) * (h.get("progress") or 0) for h in hits)
        info.update(pct=round(100 * done / total) if total else pct, source="qbittorrent",
                    speed=sum(h.get("dlspeed") or 0 for h in hits),
                    eta=max(h.get("eta") or 0 for h in hits), seeds=sum(h.get("num_seeds") or 0 for h in hits),
                    state=hits[0].get("state"), client=hits[0].get("_client"))
    else:
        info["eta"] = max((_parse_timeleft(d.get("timeLeft")) or 0) for d in downloads) or None
        st = str(downloads[0].get("status") or "").lower()
        info["state"] = {"paused": "pausedDL", "queued": "queuedDL", "warning": "stalledDL",
                         "failed": "error", "completed": "uploading"}.get(st, "downloading")
    return info


def _norm(text):
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t.replace("&", " and ")).split())


def _find_torrent(torrents, titles, year, media):
    """Torrent i qBittorrent vars namn innehåller titeln (och året för filmer). Bästa träffen eller None."""
    best = None
    for t in torrents.values():
        if (t.get("progress") or 0) >= 1:
            continue
        name = " " + _norm(t.get("name")) + " "
        for title in titles:
            nt = _norm(title)
            if len(nt) < 2 or f" {nt} " not in name:
                continue
            if media == "movie" and year and str(year) not in name:
                continue
            if not best or t.get("added_on", 0) > best.get("added_on", 0):
                best = t
    return best


STEPS = [("requested", "Begärd"), ("approved", "Godkänd"), ("found", "Hittad"), ("download", "Laddas ner"),
         ("done", "Klar"), ("plex", "I Plex")]


def _epoch(v):
    """Seerr-tid (ISO) eller databasens "YYYY-MM-DD HH:MM:SS" (UTC) -> unix-tid."""
    if not v:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    v = str(v)
    if " " in v and "T" not in v:
        v = v.replace(" ", "T") + "Z"
    return arr._ts(v)


def _gb(n):
    if not n:
        return None
    g = n / 1_000_000_000
    return (f"{g:.1f} GB" if g >= 1 else f"{n / 1_000_000:.0f} MB").replace(".", ",")


def _dur(sec):
    if sec is None or sec < 0:
        return None
    m = int(sec // 60)
    if m < 60:
        return f"{max(m, 1)} min"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _track(c):
    """Sex fasta steg (Begärd → Godkänd → Hittad → Laddas ner → Klar → I Plex) med tider, plus en tidslinje.

    c: media, requested_at, requested_by, approval (approved/auto/pending/declined/waiting/none), approved_at,
       approved_by, add_failed, arr (arr.detail eller None), seerr_status (mediastatus), seerr_downloads,
       torrents, plex ({at, rk, library} eller None), own (egna händelser), can_search
    Inga namn på tjänsterna bakom (Radarr, Sonarr, Seerr, nedladdningsklient) – bara vad som händer.
    """
    now = int(time.time())
    S = {k: {"key": k, "label": lab, "state": "todo", "at": None, "by": None, "sub": None} for k, lab in STEPS}
    ev = []
    is_tv = c["media"] == "tv"
    plex_info = c.get("plex")
    det = c.get("arr") or None
    if det and (det.get("error") and not det.get("exists")):
        det = None if det.get("error") == "not-configured" else det

    # 1. Begärd
    S["requested"].update(state="done", at=c.get("requested_at"), by=c.get("requested_by"))
    ev.append({"at": c.get("requested_at"), "text": "Begärd" + (f" av {c['requested_by']}" if c.get("requested_by") else ""),
               "step": "requested", "state": "done"})

    # 2. Godkänd
    ap, ap_at = c.get("approval"), c.get("approved_at")
    problem = None
    if ap == "declined":
        S["approved"].update(state="failed", label="Nekad", at=ap_at, by=c.get("approved_by"))
        ev.append({"at": ap_at, "text": "Nekad" + (f" av {c['approved_by']}" if c.get("approved_by") else ""),
                   "step": "approved", "state": "failed"})
        problem = "Nekad"
    elif ap in ("approved", "auto"):
        at = ap_at or c.get("requested_at")
        by = c.get("approved_by") or "automatiskt"
        after = (at - c["requested_at"]) if at and c.get("requested_at") else None
        S["approved"].update(state="done", at=at, by=by, sub=("efter " + _dur(after)) if after and after >= 60 else None)
        ev.append({"at": at, "text": ("Godkänd av " + by) if by != "automatiskt" else "Godkänd automatiskt",
                   "sub": S["approved"]["sub"], "step": "approved", "state": "done"})
    elif ap == "pending":
        S["approved"].update(state="current", label="Väntar på godkännande")
    elif ap == "waiting":
        late = c.get("requested_at") and now - c["requested_at"] > 1800
        S["approved"].update(state="current", label="Tas emot",
                             sub="har inte plockats upp än" if late else "plockas upp inom några minuter")
    if plex_info and S["approved"]["state"] != "done" and ap != "declined":
        S["approved"].update(state="done", label="Godkänd")

    hist = (det or {}).get("history") or []
    # Bara det som hänt efter önskan (en serie/film kan ha laddats ner tidigare)
    if c.get("requested_at"):
        hist = [h for h in hist if (h.get("at") or 0) >= c["requested_at"] - 120]
    grabs = [h for h in hist if h["kind"] == "grabbed"]
    last_grab = grabs[-1] if grabs else None
    imports = [h for h in hist if h["kind"] == "imported"]
    fails = [h for h in hist if h["kind"] == "failed" and (not last_grab or (h["at"] or 0) >= (last_grab["at"] or 0))]
    downloads = (det or {}).get("downloads") or c.get("seerr_downloads") or []
    seerr_status = c.get("seerr_status")
    has_file = bool(det and det.get("has_file")) or seerr_status == 5
    partly = bool(det and is_tv and det.get("files") and not det.get("has_file")) or seerr_status == 4
    in_plex = bool(plex_info)
    importing = any(str(d.get("state") or "") in ("importPending", "importing") for d in downloads)
    quality = None
    if det and det.get("file") and det["file"].get("quality"):
        quality = det["file"]["quality"]
    elif downloads and downloads[0].get("quality"):
        quality = downloads[0]["quality"]
    elif last_grab:
        quality = last_grab.get("quality")

    for h in hist:
        if h["kind"] == "grabbed":
            ev.append({"at": h["at"], "text": "Hittad" + (f" · {h['quality']}" if h.get("quality") else ""),
                       "step": "found", "state": "done"})
        elif h["kind"] == "failed":
            ev.append({"at": h["at"], "text": "Nedladdningen misslyckades", "step": "download", "state": "failed"})
    for o in c.get("own") or []:
        ev.append({"at": o["at"], "text": "Sökte igen", "sub": f"av {o['by']}" if o.get("by") else None,
                   "step": "found", "state": "done"})

    if c.get("add_failed") and not in_plex:
        if S["approved"]["state"] == "done":
            S["found"].update(state="failed", label="Sökningen kunde inte startas")
            problem = problem or "Sökningen kunde inte startas"
        else:
            S["approved"].update(state="failed", label="Kunde inte skickas")
            problem = problem or "Kunde inte skickas"
    elif problem is None and (S["approved"]["state"] == "done" or in_plex):
        # 3. Hittad
        if last_grab or downloads or has_file or partly or in_plex:
            S["found"].update(state="done", at=last_grab["at"] if last_grab else None, sub=quality)
        else:
            ls = (det or {}).get("last_search")
            base = S["approved"]["at"] or c.get("requested_at") or 0
            if ls and ls >= base - 5 and now - ls > 120:
                S["found"].update(state="failed", label="Ingen bra version hittades", at=ls,
                                  sub="söker automatiskt igen")
                ev.append({"at": ls, "text": "Ingen bra version hittades", "sub": "söker automatiskt igen",
                           "step": "found", "state": "failed"})
                problem = "Ingen bra version hittades"
            else:
                # Senaste sökningen: från bevakningen, annars Sök igen på sidan, annars godkännandet (första sökningen)
                own_at = max([o["at"] for o in c.get("own") or [] if o.get("at")] or [0])
                last, how = max(ls or 0, own_at), None
                if not last:
                    last, how = S["approved"]["at"] or 0, "när önskan godkändes"
                S["found"].update(state="current", label="Söker", last_search=last or None, last_search_note=how)

        # 4. Laddas ner
        dl = None
        if downloads and not importing:
            dl = _download_info(downloads, c.get("torrents") or {})
            if dl:
                size = sum(d.get("size") or 0 for d in downloads)
                left = sum(d.get("sizeLeft") or 0 for d in downloads)
                if dl.get("source") == "qbittorrent" and dl.get("pct") is not None and size:
                    left = int(size * (1 - dl["pct"] / 100))
                eta = dl.get("eta") if dl.get("eta") and 0 < dl["eta"] < 8640000 else None
                eta_at = now + int(eta) if eta else next((d.get("eta_at") for d in downloads if d.get("eta_at")), None)
                bad = dl.get("state") in ("error", "missingFiles") or any(
                    str(d.get("state") or "") == "failedPending" or str(d.get("tstatus") or "") == "error" for d in downloads)
                stalled = dl.get("state") in ("stalledDL", "pausedDL", "stoppedDL", "queuedDL") or any(
                    str(d.get("tstatus") or "") == "warning" for d in downloads)
                dl = {"pct": dl.get("pct"), "eta_at": eta_at if not stalled else None,
                      "speed": _fmt_speed(dl.get("speed")) if not stalled else None,
                      "size_done": _gb(size - left) if size else None, "size_total": _gb(size) if size else None,
                      "quality": quality, "stalled": stalled,
                      "state_text": {"stalledDL": "Står still – inga källor just nu", "pausedDL": "Pausad",
                                     "stoppedDL": "Pausad", "queuedDL": "I kö"}.get(dl.get("state"))
                      if stalled else None}
                started = next((d.get("added") for d in downloads if d.get("added")), None) or (last_grab or {}).get("at")
                if bad:
                    S["download"].update(state="failed", label="Nedladdningen misslyckades", at=now)
                    problem = problem or "Nedladdningen misslyckades"
                else:
                    S["download"].update(state="current", at=started,
                                         sub=(f"{dl['pct']} %" if dl.get("pct") is not None else None))
                    ev.append({"at": started, "text": "Laddas ner" + (f" · {dl['pct']} %" if dl.get("pct") is not None else ""),
                               "step": "download", "state": "current"})
        elif fails and not has_file and not in_plex and not importing:
            f = fails[-1]
            S["download"].update(state="failed", label="Nedladdningen misslyckades", at=f["at"])
            problem = problem or "Nedladdningen misslyckades"
        elif has_file or in_plex or importing:
            imp = imports[-1] if imports else None
            took = (imp["at"] - last_grab["at"]) if imp and last_grab and imp.get("at") and last_grab.get("at") else None
            fsize = ((det or {}).get("file") or {}).get("size") or (imp or {}).get("size") or (last_grab or {}).get("size")
            S["download"].update(state="done", label="Nedladdad", at=(imp or {}).get("at"),
                                 sub=" på ".join(x for x in [_gb(fsize), _dur(took)] if x) or None)
            if imp:
                ev.append({"at": imp["at"], "text": "Nedladdad" + (f" · {S['download']['sub']}" if S["download"]["sub"] else ""),
                           "step": "download", "state": "done"})
        elif partly:
            S["download"].update(state="current", sub=f"{det['files']} av {det['total']} avsnitt" if det else None)
        elif S["found"]["state"] == "done":
            S["download"].update(state="current")
        S["download"]["dl"] = dl

        # 5. Klar (importerad och sparad)
        if has_file or in_plex:
            at = ((det or {}).get("file") or {}).get("at") or (imports[-1]["at"] if imports else None)
            if at and c.get("requested_at") and at < c["requested_at"] - 120:
                at = None                      # fanns redan innan önskan
            S["done"].update(state="done", at=at, sub=quality)
            if at:
                ev.append({"at": at, "text": "Klar och sparad", "step": "done", "state": "done"})
        elif importing:
            S["done"].update(state="current", label="Importeras")
        elif partly and det:
            S["done"].update(state="current", label="Delvis klar", sub=f"{det['files']} av {det['total']} avsnitt")

        # 6. I Plex
        if in_plex:
            S["plex"].update(state="done", at=plex_info.get("at"), sub=plex_info.get("library"))
            ev.append({"at": plex_info.get("at"), "text": "Finns i Plex", "step": "plex", "state": "done"})
        elif has_file or partly:
            S["plex"].update(state="current", label="Snart i Plex", sub="syns efter nästa genomsökning")
    elif in_plex:
        S["plex"].update(state="done", at=plex_info.get("at"), sub=plex_info.get("library"))
        ev.append({"at": plex_info.get("at"), "text": "Finns i Plex", "step": "plex", "state": "done"})

    steps = [S[k] for k, _ in STEPS]
    failed = next((x for x in steps if x["state"] == "failed"), None)
    current = next((x for x in steps if x["state"] == "current"), None)
    dl = S["download"].get("dl")
    if in_plex:
        status, now_text = "done", "I Plex"
    elif failed:
        status, now_text = "problem", failed["label"]
    elif current:
        status = "pending" if current["key"] == "approved" else "active"
        now_text = current["label"]
        if current["key"] == "found":
            now_text = "Söker"
        if dl and dl.get("state_text"):
            now_text = dl["state_text"]
    else:
        status, now_text = "active", "Väntar"
    ev = [e for e in ev if e.get("at") or (e["step"] == "plex" and e["state"] == "done")]
    ev.sort(key=lambda e: (e["at"] is None, e["at"] or 0))
    return {"steps": steps, "events": ev, "status": status, "now": now_text, "quality": quality,
            "download": dl, "progress": (dl or {}).get("pct"),
            "can_search": bool(c.get("can_search")) and not in_plex and not has_file and status != "pending"
            and ap != "declined"}


def shares(conn, user_id=None):
    """Delade önskemål: {item_key: [user_id, ...]} (alla) eller {item_key: created_by} för en användare."""
    if user_id is None:
        out = {}
        for r in conn.execute("SELECT item_key, user_id FROM request_shares ORDER BY created_at"):
            out.setdefault(r["item_key"], []).append(r["user_id"])
        return out
    return {r["item_key"]: r["created_by"] for r in
            conn.execute("SELECT item_key, created_by FROM request_shares WHERE user_id=?", (user_id,))}


def own_seerr_ids(user_id):
    """Seerr-önskningar som den här personen gjort via sidan (sparade lokalt; behövs när alla önskningar
    går genom en gemensam Seerr-användare och Seerr själv inte vet vem som önskade)."""
    return {int(r[0]) for r in db.connect().execute(
        "SELECT seerr_id FROM requests WHERE user_id=? AND seerr_id IS NOT NULL", (user_id,))}


def site_requesters(conn):
    """{seerr_id: [användarnamn]} för önskningar som gjorts via sidan."""
    out = {}
    for r in conn.execute("""SELECT r.seerr_id, u.username FROM requests r JOIN users u ON u.id=r.user_id
                             WHERE r.seerr_id IS NOT NULL ORDER BY r.created_at"""):
        out.setdefault(int(r[0]), []).append(r[1])
    return out


async def _seerr_list(user_row, show_all, shared_ids=()):
    """Önskningar i Seerr: den inloggades egna (plus de som admin delat med kontot), eller allas (bara admin)."""
    params = {"take": 100, "skip": 0, "sort": "added", "filter": "all"}
    own = own_seerr_ids(user_row["id"])
    async with plex._lan_client() as c:
        sid = await plex.seerr_user_id(c, user_row)
        results = []
        if not show_all and not sid and not shared_ids and not own:
            if config.shared_seerr_user():
                return [], None
            return None, "Dina önskningar kunde inte hämtas – kontot är inte kopplat än. Be administratören."
        if show_all or sid:
            if not show_all:
                params["requestedBy"] = sid
            r = await c.get(f"{config.SEERR_URL}/api/v1/request", params=params, headers=plex._seerr_headers())
            r.raise_for_status()
            results = r.json().get("results", [])
        if not show_all:
            # Spärr ifall Seerr skulle ignorera filtret: visa aldrig någon annans önskningar
            results = [q for q in results if sid and (q.get("requestedBy") or {}).get("id") == sid]
            have = {q.get("id") for q in results}
            if own - have:
                # Gjorda via sidan genom den gemensamma Seerr-användaren: hämta hans lista en gång och plocka ut dem
                try:
                    shared_id = await plex.shared_seerr_id(c)
                except httpx.HTTPError:
                    shared_id = None
                if shared_id:
                    r = await c.get(f"{config.SEERR_URL}/api/v1/request",
                                    params={**params, "requestedBy": shared_id}, headers=plex._seerr_headers())
                    if r.status_code == 200:
                        for q in r.json().get("results", []):
                            if q.get("id") in own and q.get("id") not in have:
                                results.append(q)
                                have.add(q.get("id"))
            for i in list(own - have) + [x for x in shared_ids if x not in own]:
                if i in have:
                    continue
                try:
                    r = await c.get(f"{config.SEERR_URL}/api/v1/request/{int(i)}", headers=plex._seerr_headers())
                except httpx.HTTPError:
                    continue
                if r.status_code == 200 and isinstance(r.json(), dict) and r.json().get("id") == int(i):
                    results.append({**r.json(), "_shared": i not in own})
                    have.add(int(i))
    for q in results:
        q["_mine"] = (q.get("id") in own or (bool(sid) and (q.get("requestedBy") or {}).get("id") == sid)) \
            and not q.get("_shared")
    return results, None


_arr_ids = {}       # (kind, lokalt id) -> (tid, arr-id)


async def _arr_id_for(mtype, lid, hint=None):
    """Radarr-/Sonarr-id för en titel (Seerr anger det ofta själv), cachas i 10 min."""
    kind = arr.kind_for(mtype)
    if not arr.configured(kind):
        return kind, None
    if hint:
        return kind, hint
    hit = _arr_ids.get((kind, lid))
    if hit and time.time() - hit[0] < 600:
        return kind, hit[1]
    try:
        _k, aid = await arr.find_id({"id": lid, "media_type": mtype})
    except Exception:  # noqa: BLE001
        aid = None
    _arr_ids[(kind, lid)] = (time.time(), aid)
    return kind, aid


def _plex_info(conn, lids):
    """Plex-uppgifter per lokalt id: när den kom in, ratingKey och bibliotek."""
    if not lids:
        return {}
    rows = conn.execute("""SELECT i.tmdb_id, i.rating_key, i.added_at, s.title AS library FROM plex_items i
        LEFT JOIN plex_sections s ON s.key=i.section_key WHERE i.tmdb_id IN (%s)""" % ",".join("?" * len(lids)),
                        list(lids)).fetchall()
    out = {}
    for r in rows:
        if r["tmdb_id"] not in out or (r["added_at"] or 0) > (out[r["tmdb_id"]]["at"] or 0):
            out[r["tmdb_id"]] = {"rk": r["rating_key"], "at": r["added_at"], "library": r["library"]}
    for lid in lids:      # i Plex enligt biblioteket men utan post (t.ex. äldre synk)
        if lid not in out and conn.execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (lid,)).fetchone():
            row = conn.execute("SELECT rating_key, added_at FROM plex_library WHERE tmdb_id=?", (lid,)).fetchone()
            out[lid] = {"rk": row["rating_key"], "at": row["added_at"], "library": None}
    return out


def _own_events(conn, lids):
    out = {}
    if not lids:
        return out
    for r in conn.execute("""SELECT e.movie_id, e.at, e.kind, u.username FROM request_events e LEFT JOIN users u
            ON u.id=e.user_id WHERE e.movie_id IN (%s) ORDER BY e.at""" % ",".join("?" * len(lids)), list(lids)):
        out.setdefault(r["movie_id"], []).append({"at": r["at"], "kind": r["kind"], "by": r["username"]})
    return out


async def server_name():
    """Plex-serverns namn (cachas i databasen)."""
    name = db.get_meta("plex_server_name")
    if name or not (config.PLEX_URL and config.PLEX_TOKEN):
        return name
    try:
        async with plex._lan_client() as c:
            r = await c.get(f"{config.PLEX_URL}/", headers={"Accept": "application/json", "X-Plex-Token": config.PLEX_TOKEN})
            name = (r.json().get("MediaContainer") or {}).get("friendlyName") if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        name = None
    if name:
        db.set_meta("plex_server_name", name)
    return name


THEMES = ("A", "B", "C", "D")


def theme():
    t = (db.get_meta("requests_theme") or "C").upper()
    return t if t in THEMES else "C"


async def build(user_row, scope="mine"):
    import asyncio
    # Bara admin får se allas önskningar
    show_all = bool(user_row["is_admin"]) and scope == "all"
    key = (user_row["id"], show_all)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 15:
        return hit[1]

    conn = db.connect()
    plex_ids = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    note = None
    mode = config.request_mode()
    wl_rows = conn.execute("SELECT user_id, movie_id, created_at FROM requests WHERE status IN ('watchlist','sent','available')"
                           + ("" if show_all else f" AND user_id={int(user_row['id'])}")).fetchall()
    watchlist_at = {r["movie_id"]: r["created_at"] for r in wl_rows if r["created_at"]}

    raw = []      # (bas, ctx-delar, arr-tips)
    use_seerr = config.request_backend() == "seerr" and not (accounts.is_local(user_row) and not user_row["is_admin"])
    my_shares = {} if show_all else shares(conn, user_row["id"])
    if use_seerr:
        try:
            results, note = await _seerr_list(user_row, show_all, [int(k[4:]) for k in my_shares
                                                                     if k.startswith("req-") and k[4:].isdigit()])
        except (httpx.HTTPError, ValueError):
            results, note = None, "Statusen kunde inte hämtas just nu. Försök igen om en stund."
        # Önskningar gjorda via sidan: namnet på sidan visas (även om inställningen senare tagits bort)
        via_site = site_requesters(conn)
        for q in results or []:
            media = q.get("media") or {}
            mtype = "tv" if (q.get("type") or media.get("mediaType")) == "tv" else "movie"
            tmdb_id = media.get("tmdbId")
            if not tmdb_id:
                continue
            info = await _title(mtype, tmdb_id)
            lid = _local_id(mtype, tmdb_id)
            who = q.get("requestedBy") or {}
            if via_site.get(q.get("id")):
                # Önskad via sidan genom den gemensamma Seerr-användaren: visa vem på sidan som önskade.
                # Bara admin ser andras namn; övriga ser sitt eget.
                names = via_site[q.get("id")] if user_row["is_admin"] else \
                    ([user_row["username"]] if q.get("_mine") else [])
                if names:
                    who = {**who, "displayName": ", ".join(names)}
            mod = q.get("modifiedBy") or {}
            rs = SEERR_REQ.get(q.get("status"), "pending")
            approval = {"approved": "approved", "completed": "approved", "declined": "declined",
                        "failed": "approved"}.get(rs, "pending")
            if media.get("status") in (3, 4, 5) and approval == "pending":
                approval = "approved"
            req_at = _epoch(watchlist_at.get(lid)) if mode == "watchlist" and watchlist_at.get(lid) else None
            req_at = min(x for x in [req_at, _epoch(q.get("createdAt"))] if x) if (req_at or q.get("createdAt")) else None
            raw.append(({
                "id": f"req-{q.get('id')}", "source": "remote", "media_type": mtype,
                "title": info["title"], "year": info["year"], "poster_url": poster_url(info["poster_path"], "w185"),
                "url": f"/movies/{lid}" if info["in_db"] else None,
                "requested_by": who.get("displayName") or who.get("plexUsername") or who.get("email"),
                "created_at": q.get("createdAt"), "mine": q.get("_mine", False),
                "deletable": bool(user_row["is_admin"]) or bool(q.get("_mine")), "movie_id": lid,
                "shared": bool(q.get("_shared")),
                "seasons": len(q.get("seasons") or []) or None, "_title_info": info,
            }, {
                "media": mtype, "requested_at": req_at,
                "requested_by": who.get("displayName") or who.get("plexUsername"),
                "approval": "auto" if approval == "approved" and not mod.get("id") else approval,
                "approved_at": _epoch(q.get("updatedAt")) if approval in ("approved", "declined") else None,
                "approved_by": (mod.get("displayName") or mod.get("plexUsername")) if mod.get("id") else None,
                "add_failed": rs == "failed",
                "seerr_status": media.get("status"), "seerr_downloads": media.get("downloadStatus") or [],
                "plex_at": _epoch(media.get("mediaAddedAt")),
            }, media.get("externalServiceId")))
        local_where = "((r.seerr_id IS NULL AND r.status IN ('failed','watchlist')) OR r.backend IN ('radarr','sonarr'))"
    else:
        local_where = "1=1"
    seerr_lids = {b["movie_id"] for b, _c, _h in raw}

    shared_local = [int(k[6:]) for k in my_shares if k.startswith("local-") and k[6:].isdigit()]
    mine_sql = f"r.user_id={int(user_row['id'])}" + (f" OR r.id IN ({','.join(map(str, shared_local))})" if shared_local else "")
    where = local_where + ("" if show_all else f" AND ({mine_sql})")
    rows = conn.execute(f"""SELECT r.*, u.username, m.title, m.year, m.poster_path, m.media_type mt FROM requests r
            JOIN users u ON u.id=r.user_id JOIN movies m ON m.id=r.movie_id WHERE {where}
            ORDER BY r.created_at DESC""").fetchall()
    for r in rows:
        if r["backend"] not in ("radarr", "sonarr") and r["movie_id"] in seerr_lids:
            continue   # finns redan via önskningstjänsten ovan
        arrb = r["backend"] in ("radarr", "sonarr")
        if arrb:
            approval = "auto"
        elif r["status"] == "watchlist":
            approval = "waiting" if config.request_backend() == "seerr" else "none"
        else:
            approval = "none"
        raw.append(({
            "id": f"local-{r['id']}", "local_id": r["id"], "source": "local", "media_type": r["mt"] or "movie",
            "title": r["title"], "year": r["year"], "poster_url": poster_url(r["poster_path"], "w185"),
            "url": f"/movies/{r['movie_id']}", "requested_by": r["username"], "created_at": r["created_at"],
            "mine": r["user_id"] == user_row["id"], "shared": r["user_id"] != user_row["id"] and not show_all,
            "deletable": bool(user_row["is_admin"]) or r["user_id"] == user_row["id"], "movie_id": r["movie_id"],
        }, {
            "media": r["mt"] or "movie", "requested_at": _epoch(r["created_at"]), "requested_by": r["username"],
            "approval": approval, "approved_at": _epoch(r["created_at"]) if arrb else None, "approved_by": None,
            "add_failed": r["status"] == "failed",
        }, r["arr_id"] if arrb else None))

    # Detaljer från bevakningen (sökning/nedladdning) parallellt
    async def details(base, hint):
        lid = base["movie_id"]
        if lid in plex_ids and not hint:
            return None, None, None
        kind, aid = await _arr_id_for(base["media_type"], lid, hint)
        if not aid:
            return kind, None, None
        return kind, aid, await arr.detail(kind, aid)
    dets = await asyncio.gather(*(details(b, h) for b, _c, h in raw))
    need_torrents = any((d and d[2] and d[2].get("downloads")) for d in dets) or any(
        c.get("seerr_downloads") for _b, c, _h in raw)
    torrents = await _qbit_torrents() if need_torrents else {}
    lids = {b["movie_id"] for b, _c, _h in raw}
    pinfo = _plex_info(conn, lids & plex_ids)
    own = _own_events(conn, lids)
    sname = await server_name() if pinfo else None

    items = []
    for (base, ctx, _h), (kind, aid, det) in zip(raw, dets):
        lid = base["movie_id"]
        p = pinfo.get(lid)
        if p and not p.get("at") and ctx.get("plex_at"):
            p = {**p, "at": ctx["plex_at"]}
        ctx.update(arr=det, torrents=torrents, plex=p, can_search=bool(aid) and not base.get("shared"),
                   own=[o for o in own.get(lid, []) if o["kind"] == "search"])
        if not det and not ctx.get("seerr_downloads") and ctx.get("seerr_status") in (2, 3) \
                and ctx.get("approval") in ("approved", "auto") and config.QBITTORRENTS and any(q["url"] for q in config.QBITTORRENTS):
            # Statusen har inte rapporterat nedladdningen än: leta upp den i nedladdningsklienten på titel och år
            torrents = torrents or await _qbit_torrents()
            hit = _find_torrent(torrents, [base["title"]], base.get("year"), base["media_type"])
            if hit:
                ctx["seerr_downloads"] = [{"downloadId": hit["hash"], "size": hit.get("size"),
                                           "sizeLeft": int((hit.get("size") or 0) * (1 - (hit.get("progress") or 0)))}]
                ctx["torrents"] = torrents
        tr = _track(ctx)
        pst = next((x for x in tr["steps"] if x["key"] == "plex"), None)
        if pst and pst["state"] == "current" and plex.configured():
            if plex.watch_for(lid, base["media_type"]):
                pst["sub"] = "letar i Plex var 5:e minut"
        base.pop("_title_info", None)
        plex_out = None
        if p:
            plex_out = {"server": sname, "library": p.get("library"), "rating_key": p.get("rk"),
                        "open_url": None if accounts.is_local(user_row) else config.plex_web_url(p.get("rk"))}
        items.append({**base, **tr, "summary": tr["now"], "plex": plex_out,
                      "failed": tr["status"] == "problem", "done": tr["status"] == "done"})
    # Admin: vilka andra användare önskan visas för. Användaren: vem som önskade den åt en.
    if user_row["is_admin"]:
        all_sh = shares(conn)
        names = {r["id"]: r["username"] for r in conn.execute("SELECT id, username FROM users")}
        for it in items:
            it["shared_with"] = [{"id": i, "name": names.get(i) or "?"} for i in all_sh.get(it["id"], [])]
    for it in items:
        if it.get("shared"):
            it["deletable"] = False
            it["shared_by"] = it.get("requested_by")
    items.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
    data = {"items": items, "note": note, "theme": theme(),
            "is_admin": bool(user_row["is_admin"]), "scope": "all" if show_all else "mine",
            "flow": "arr" if accounts.is_local(user_row) and not user_row["is_admin"] else "plex"}
    _cache[key] = (time.time(), data)
    return data


def invalidate():
    _cache.clear()


async def seerr_request(user_row, seerr_id):
    """En Seerr-önskan (ur listan med allas önskningar), med _mine satt för user_row. None om den inte finns."""
    results, _ = await _seerr_list(user_row, True)
    sid = None
    async with plex._lan_client() as c:
        sid = await plex.seerr_user_id(c, user_row)
    for q in results or []:
        if str(q.get("id")) == str(seerr_id):
            q["_mine"] = (q.get("id") in own_seerr_ids(user_row["id"])
                          or (bool(sid) and (q.get("requestedBy") or {}).get("id") == sid))
            return q, results
    return None, results

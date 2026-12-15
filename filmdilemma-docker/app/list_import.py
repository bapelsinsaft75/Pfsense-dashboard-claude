"""Importera en lista från IMDb, Letterboxd eller mdblist till Mina listor.

* mdblist: länk till en lista (mdblist.com/lists/<användare>/<namn>). Hämtas via mdblist:s API med
  MDBLIST_API_KEY (nyckeln skickas bara till api.mdblist.com och syns aldrig i loggar eller felmeddelanden);
  utan nyckel provas listans publika JSON. Både filmer och serier tas med (TMDB- och IMDb-id).

* Letterboxd: länk till en lista (letterboxd.com/<användare>/list/<namn>/) eller en bevakningslista
  (letterboxd.com/<användare>/watchlist/). Sidorna läses en i taget (100 titlar per sida).
* IMDb: länk till en lista (imdb.com/list/ls…/). IMDb stoppar ofta automatiska hämtningar – då kan
  listans CSV-export (IMDb: listan → Exportera) eller den sparade sidan (Ctrl+S) laddas upp i stället.

Bara de här adresserna hämtas (adressen byggs om av id:t i länken). Titlarna matchas mot sidan
(IMDb-id, annars titel och år); det som saknas hämtas från TMDB. Användaren ser resultatet först
och skapar sedan listan.
"""
import asyncio
import html
import json
import logging
import re
import secrets
import time

import httpx

from . import bg, config, db, rating_import, tmdb_import, userlists

log = logging.getLogger("list_import")

UA = "Filmkvall/1.0 (self-hosted; list import)"
MAX_PAGES = 12            # Letterboxd: 100 per sida, IMDb: upp till 250 per sida
JOB_TTL = 3600
_jobs = {}


class ListImportError(Exception):
    pass


# ------------------------------------------------------------------ tolka länken

def parse_url(url):
    """('letterboxd', 'användare/list/namn') | ('letterboxd', 'användare/watchlist') | ('imdb', 'ls123') | fel."""
    u = (url or "").strip()
    m = re.match(r"^(?:https?://)?(?:www\.|m\.)?imdb\.com/(?:[a-z]{2}/)?list/(ls\d{6,12})", u, re.I)
    if m:
        return "imdb", m.group(1).lower()
    m = re.match(r"^(?:https?://)?(?:www\.)?letterboxd\.com/([A-Za-z0-9_]{2,40})/list/([a-z0-9-]{1,160})/?", u, re.I)
    if m:
        return "letterboxd", "%s/list/%s" % (m.group(1), m.group(2).lower())
    m = re.match(r"^(?:https?://)?(?:www\.)?letterboxd\.com/([A-Za-z0-9_]{2,40})/watchlist/?", u, re.I)
    if m:
        return "letterboxd", "%s/watchlist" % m.group(1)
    m = re.match(r"^(?:https?://)?(?:www\.)?mdblist\.com/lists/([A-Za-z0-9_.-]{1,60})/([A-Za-z0-9_-]{1,160})/?(?:[?#].*)?$", u, re.I)
    if m:
        return "mdblist", "%s/%s" % (m.group(1), m.group(2))
    if re.match(r"^(?:https?://)?boxd\.it/", u, re.I):
        raise ListImportError("Korta boxd.it-länkar fungerar inte – öppna listan och kopiera adressen från webbläsaren.")
    raise ListImportError("Klistra in en länk till en lista på IMDb (imdb.com/list/ls…), Letterboxd "
                          "(letterboxd.com/…/list/…) eller mdblist (mdblist.com/lists/…/…).")


def _name_year(s):
    s = html.unescape(s or "").strip()
    m = re.match(r"^(.*?)\s*\((\d{4})\)\s*$", s)
    return (m.group(1), int(m.group(2))) if m else (s, None)


def _meta(page, prop):
    m = re.search(r'<meta (?:property|name)="%s" content="([^"]*)"' % re.escape(prop), page)
    return html.unescape(m.group(1)).strip() if m else ""


# ------------------------------------------------------------------ hämta

async def _get(c, url):
    r = await c.get(url)
    if r.status_code == 404:
        raise ListImportError("Listan finns inte (eller är privat).")
    if r.status_code in (202, 403, 429) or (r.status_code == 200 and not r.text.strip()):
        return None          # stoppad som robot
    r.raise_for_status()
    return r.text


async def _letterboxd(c, path, job):
    items, name, desc = [], "", ""
    seen = set()
    for page in range(1, MAX_PAGES + 1):
        url = "https://letterboxd.com/%s/%s" % (path, "" if page == 1 else "page/%d/" % page)
        text = await _get(c, url)
        if text is None:
            raise ListImportError("Letterboxd svarade inte som väntat. Försök igen om en stund.")
        if page == 1:
            name = _meta(text, "og:title") or path.split("/")[-1].replace("-", " ").title()
            desc = _meta(text, "og:description")
            if path.endswith("/watchlist"):
                name = "Bevakningslista från Letterboxd (%s)" % path.split("/")[0]
        found = 0
        for tag in re.findall(r"<[^>]*data-item-slug=\"[^\"]+\"[^>]*>", text):
            slug = re.search(r'data-item-slug="([^"]+)"', tag).group(1)
            if slug in seen:
                continue
            seen.add(slug)
            nm = re.search(r'data-item-name="([^"]*)"', tag)
            title, year = _name_year(nm.group(1) if nm else slug)
            link = re.search(r'data-item-link="(/film/[^"]+/)"', tag)
            items.append({"title": title, "year": year, "lb": link.group(1) if link else "/film/%s/" % slug})
            found += 1
        job["fetched"] = len(items)
        if not found or ('/page/%d/"' % (page + 1)) not in text:
            break
        await asyncio.sleep(0.4)
    return name, desc, items


def _mdb_items(data):
    """mdblist-svar (lista, eller {"movies": [...], "shows": [...]}) -> titlar med TMDB/IMDb-id."""
    rows = []
    if isinstance(data, dict):
        for k in ("movies", "shows", "items"):
            if isinstance(data.get(k), list):
                rows += data[k]
    elif isinstance(data, list):
        rows = data
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        ids = r.get("ids") if isinstance(r.get("ids"), dict) else {}
        media = str(r.get("mediatype") or r.get("type") or "").lower()
        tv = media in ("show", "tv", "series")
        imdb = ids.get("imdb") or r.get("imdb_id")
        # mdblist: "id" är TMDB-id när raden har "mediatype" (både API:t och den öppna /json-varianten)
        tmdb = ids.get("tmdb") or r.get("tmdb_id") or (r.get("id") if (media or not imdb) else None)
        try:
            tmdb = int(tmdb) if tmdb else None
        except (TypeError, ValueError):
            tmdb = None
        imdb = imdb if isinstance(imdb, str) and re.fullmatch(r"tt\d{5,10}", imdb) else None
        if not (tmdb or imdb):
            continue
        y = r.get("release_year") or r.get("year")
        try:
            y = int(y) if y else None
        except (TypeError, ValueError):
            y = None
        out.append({"title": str(r.get("title") or imdb or tmdb)[:200], "year": y, "imdb": imdb,
                    "tmdb": tmdb, "tv": tv})
    return out


async def _mdblist(c, path, job, with_info=True):
    """with_info=False hoppar över anropet för listans namn (samlingar har eget namn) – sparar API-anrop."""
    user, slug = path.split("/", 1)
    key = config.MDBLIST_API_KEY
    name = slug.replace("-", " ").replace("_", " ").strip().capitalize()
    desc = ""
    items = []
    try:
        if key and with_info:
            info = await c.get("https://api.mdblist.com/lists/%s/%s" % (user, slug), params={"apikey": key})
            if info.status_code in (401, 403):
                raise ListImportError("mdblist godtog inte API-nyckeln (MDBLIST_API_KEY).")
            if info.status_code == 404:
                raise ListImportError("Listan finns inte på mdblist (eller är privat).")
            if info.status_code == 429:
                raise ListImportError("mdblist säger att för många anrop gjorts i dag. Försök igen senare.")
            if info.status_code == 200:
                d = info.json()
                d = d[0] if isinstance(d, list) and d else d
                if isinstance(d, dict):
                    name = d.get("name") or name
                    desc = d.get("description") or ""
        if key:
            offset = 0
            while len(items) < userlists.MAX_ITEMS:
                r = await c.get("https://api.mdblist.com/lists/%s/%s/items" % (user, slug),
                                params={"apikey": key, "limit": 1000, "offset": offset})
                if r.status_code in (401, 403):
                    raise ListImportError("mdblist godtog inte API-nyckeln (MDBLIST_API_KEY).")
                if r.status_code == 404:
                    raise ListImportError("Listan finns inte på mdblist (eller är privat).")
                if r.status_code == 429:
                    raise ListImportError("mdblist säger att för många anrop gjorts i dag. Försök igen senare.")
                if r.status_code != 200:
                    raise ListImportError("mdblist svarade inte som väntat (fel %d)." % r.status_code)
                page = _mdb_items(r.json())
                items += page
                job["fetched"] = len(items)
                if len(page) < 1000:
                    break
                offset += 1000
                await asyncio.sleep(0.3)
        else:
            r = await c.get("https://mdblist.com/lists/%s/%s/json" % (user, slug))
            if r.status_code == 404:
                raise ListImportError("Listan finns inte på mdblist (eller är privat).")
            if r.status_code != 200 or "json" not in (r.headers.get("content-type") or ""):
                raise ListImportError("mdblist lämnade inte ut listan utan API-nyckel. Lägg in din nyckel som "
                                      "variabeln MDBLIST_API_KEY i Unraid och försök igen.")
            items = _mdb_items(r.json())
            job["fetched"] = len(items)
    except httpx.HTTPError as ex:
        # Inte str(ex): den innehåller adressen, och med den nyckeln
        raise ListImportError("Kunde inte nå mdblist (%s). Försök igen om en stund." % type(ex).__name__) from None
    except ValueError:
        raise ListImportError("mdblist svarade inte som väntat.") from None
    seen, out = set(), []
    for it in items:
        k = ("tv" if it["tv"] else "m", it["tmdb"] or it["imdb"])
        if k not in seen:
            seen.add(k)
            out.append(it)
    return name, desc, out


async def _resolve_tmdb(items, job):
    """Titlar med TMDB-id (mdblist): koppla direkt, hämta det som saknas från TMDB."""
    conn = db.connect()
    want_m, want_t = [], []
    for it in items:
        if it.get("mid") or not it.get("tmdb"):
            continue
        mid = it["tmdb"] + db.TV_OFFSET if it["tv"] else it["tmdb"]
        if conn.execute("SELECT 1 FROM movies WHERE id=?", (mid,)).fetchone():
            it["mid"] = mid
        else:
            (want_t if it["tv"] else want_m).append(it["tmdb"])
    if (want_m or want_t) and tmdb_import.configured():
        await tmdb_import.import_titles(list(dict.fromkeys(want_m)), list(dict.fromkeys(want_t)))
        for it in items:
            if it.get("mid") or not it.get("tmdb"):
                continue
            mid = it["tmdb"] + db.TV_OFFSET if it["tv"] else it["tmdb"]
            if conn.execute("SELECT 1 FROM movies WHERE id=?", (mid,)).fetchone():
                it["mid"] = mid
    job["done"] = sum(1 for it in items if it.get("mid"))


def _imdb_ids(text):
    """Titel-id:n i listans ordning: helst ur JSON-LD (ItemList), annars ur sidans data."""
    out = []
    for blob in re.findall(r'<script type="application/ld\+json">(.*?)</script>', text, re.S):
        try:
            d = json.loads(blob)
        except ValueError:
            continue
        for el in (d.get("itemListElement") or []) if isinstance(d, dict) else []:
            it = el.get("item") if isinstance(el, dict) else None
            url = (it or {}).get("url") or (el.get("url") if isinstance(el, dict) else "") or ""
            m = re.search(r"/title/(tt\d+)", url)
            if m:
                nm = (it or {}).get("name") or ""
                out.append((m.group(1), html.unescape(nm)))
    if out:
        return out
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.S)
    src = m.group(1) if m else text
    ids = []
    for tt in re.findall(r'"(tt\d{7,9})"', src) or re.findall(r"/title/(tt\d{7,9})/", src):
        if tt not in ids:
            ids.append(tt)
    return [(tt, "") for tt in ids]


async def _imdb(c, lid, job):
    items, seen, name, desc = [], set(), "", ""
    for page in range(1, MAX_PAGES + 1):
        text = await _get(c, "https://www.imdb.com/list/%s/%s" % (lid, "" if page == 1 else "?page=%d" % page))
        if text is None:
            if page == 1:
                raise ListImportError("IMDb stoppade hämtningen. Öppna listan på imdb.com, spara sidan (Ctrl+S) "
                                      "och ladda upp filen här i stället – eller ladda upp listans CSV-export.")
            break
        if page == 1:
            name = re.sub(r"\s*[-|]\s*IMDb\s*$", "", _meta(text, "og:title")) or lid
            desc = _meta(text, "og:description")
        new = 0
        for tt, nm in _imdb_ids(text):
            if tt in seen:
                continue
            seen.add(tt)
            items.append({"imdb": tt, "title": nm or tt, "year": None})
            new += 1
        job["fetched"] = len(items)
        if not new:
            break
        await asyncio.sleep(0.4)
    return name, desc, items


def parse_html(raw):
    """En IMDb-lista sparad från webbläsaren (Spara sida som … eller källkoden via Ctrl+U)."""
    text = rating_import._decode(raw)
    if 'id="viewsource"' in text[:3000]:          # Firefox källkodsvy: koden ligger som text i sidan
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    ids = _imdb_ids(text)
    if not ids:
        raise ListImportError("Hittade ingen IMDb-lista i filen. Spara listans sida från imdb.com (Ctrl+S) och försök igen.")
    name = re.sub(r"\s*[-|]\s*IMDb\s*$", "", _meta(text, "og:title"))
    return name, [{"imdb": tt, "title": nm or tt, "year": None} for tt, nm in ids]


def parse_csv(raw):
    """IMDb:s CSV-export av en lista (Position, Const, Title, Year, …)."""
    rows, heads = rating_import._rows(rating_import._decode(raw))
    if "const" not in heads:
        raise ListImportError("Det här ser inte ut som en lista exporterad från IMDb (kolumnen Const saknas).")
    if "position" in heads:
        rows.sort(key=lambda r: int(r.get("position") or 0) if (r.get("position") or "").isdigit() else 10 ** 6)
    out, seen = [], set()
    for r in rows:
        tt = r.get("const", "")
        if not tt.startswith("tt") or tt in seen or r.get("title type", "").lower() in rating_import.IMDB_SKIP:
            continue
        seen.add(tt)
        out.append({"imdb": tt, "title": r.get("title") or r.get("original title") or tt, "year": rating_import._year(r.get("year"))})
    return out


# ------------------------------------------------------------------ matcha

async def _resolve_letterboxd(c, items, job):
    """Titlar som inte hittas lokalt: filmsidan på Letterboxd anger TMDB-id (film eller serie)."""
    conn = db.connect()
    rest = [it for it in items if not it.get("mid")]
    sem = asyncio.Semaphore(4)

    async def one(it):
        async with sem:
            try:
                text = await _get(c, "https://letterboxd.com" + it["lb"])
            except Exception:  # noqa: BLE001
                text = None
            job["done"] += 1
        if not text:
            return
        mid = re.search(r'data-tmdb-id="(\d+)"', text)
        typ = re.search(r'data-tmdb-type="(\w+)"', text)
        tt = re.search(r"imdb\.com/title/(tt\d+)", text)
        if mid:
            it["tmdb"] = (int(mid.group(1)), "tv" if typ and typ.group(1) == "tv" else "movie")
        elif tt:
            it["imdb"] = tt.group(1)
    await asyncio.gather(*(one(it) for it in rest))
    movies = [it["tmdb"][0] for it in rest if it.get("tmdb") and it["tmdb"][1] == "movie"]
    shows = [it["tmdb"][0] for it in rest if it.get("tmdb") and it["tmdb"][1] == "tv"]
    if (movies or shows) and tmdb_import.configured():
        have = {r[0] for r in conn.execute("SELECT id FROM movies WHERE id IN (%s)" % ",".join(
            str(i) for i in movies + [s + db.TV_OFFSET for s in shows]))}
        t = tmdb_import.Tmdb()
        try:
            need_m = [i for i in dict.fromkeys(movies) if i not in have]
            need_s = [i for i in dict.fromkeys(shows) if i + db.TV_OFFSET not in have]
            if need_m:
                await tmdb_import.import_ids(t, need_m, conn)
            if need_s:
                await tmdb_import.import_tv_ids(t, need_s, conn)
            conn.commit()
        finally:
            await t.close()
    for it in rest:
        if it.get("tmdb"):
            tid, media = it["tmdb"]
            mid = tid + db.TV_OFFSET if media == "tv" else tid
            if conn.execute("SELECT 1 FROM movies WHERE id=?", (mid,)).fetchone():
                it["mid"] = mid


def _local(items):
    conn = db.connect()
    for it in items:
        if it.get("imdb"):
            r = conn.execute("SELECT id FROM movies WHERE imdb_id=? ORDER BY id LIMIT 1", (it["imdb"],)).fetchone()
            if r:
                it["mid"] = r["id"]
            continue
        rows = conn.execute("""SELECT id, year FROM movies WHERE (title=? COLLATE NOCASE OR original_title=? COLLATE NOCASE)
            AND (? IS NULL OR year=?)""", (it["title"], it["title"], it["year"], it["year"])).fetchall()
        if len(rows) == 1:
            it["mid"] = rows[0]["id"]


async def _run(job):
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), follow_redirects=False,
                                 headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"}) as c:
        if job["items"] is None:
            job["status"] = "fetching"
            if job["source"] == "letterboxd":
                name, desc, items = await _letterboxd(c, job["path"], job)
            elif job["source"] == "mdblist":
                name, desc, items = await _mdblist(c, job["path"], job)
            else:
                name, desc, items = await _imdb(c, job["path"], job)
            job.update(name=job["name"] or name, description=desc, items=items[:userlists.MAX_ITEMS])
        items = job["items"]
        if not items:
            raise ListImportError("Hittade inga titlar i listan.")
        job["status"], job["total"], job["done"] = "matching", len(items), 0
        if job["source"] == "mdblist":
            await _resolve_tmdb(items, job)
        _local([it for it in items if not it.get("mid") and not it.get("tmdb")])
        job["done"] = sum(1 for it in items if it.get("mid"))
        if job["source"] == "letterboxd":
            await _resolve_letterboxd(c, items, job)
        rest = [it for it in items if not it.get("mid") and it.get("imdb")]
        if rest:
            for it in rest:
                it.setdefault("year", None)
            await rating_import._match(rest, lambda local=0, remote=0: job.__setitem__("done", job["done"] + 1))


def _cleanup():
    now = time.time()
    for k in [k for k, j in _jobs.items() if now - j["created"] > JOB_TTL]:
        _jobs.pop(k, None)


def start(user_id, url=None, raw=None, filename=""):
    _cleanup()
    if any(j["user_id"] == user_id and j["status"] in ("fetching", "matching") for j in _jobs.values()):
        raise ListImportError("En import håller redan på. Vänta tills den är klar.")
    if raw is not None:
        head = raw[:4000].lstrip().lower()
        if head.startswith((b"<!doctype", b"<html")) or b"<head" in head:
            name, items = parse_html(raw)
        else:
            items = parse_csv(raw)
            name = re.sub(r"\.csv$", "", filename or "", flags=re.I).strip()
        if not items:
            raise ListImportError("Hittade inga titlar i filen.")
        name = name or "Lista från IMDb"
        source, path = "imdb", None
    else:
        source, path = parse_url(url)
        items, name = None, ""
    token = secrets.token_urlsafe(12)
    job = {"user_id": user_id, "source": source, "path": path, "created": time.time(), "status": "fetching",
           "items": items, "name": name, "description": "", "total": 0, "done": 0, "fetched": 0, "error": None}
    _jobs[token] = job

    async def run():
        try:
            await bg.run_isolated(_run, job)
            job["status"] = "ready"
        except ListImportError as ex:
            job["status"], job["error"] = "error", str(ex)
        except Exception as ex:  # noqa: BLE001
            log.exception("Listimporten misslyckades")
            job["status"], job["error"] = "error", "Importen misslyckades: %s" % type(ex).__name__
    bg.spawn(run())
    return token


def _job(token, user_id):
    j = _jobs.get(token)
    if not j or j["user_id"] != user_id:
        raise ListImportError("Importen finns inte längre. Börja om.")
    return j


def status(token, user_id):
    j = _job(token, user_id)
    d = {"status": j["status"], "source": j["source"], "name": j["name"], "error": j["error"],
         "fetched": j["fetched"], "total": j["total"], "done": min(j["done"], j["total"])}
    if j["status"] == "ready":
        found = [it for it in j["items"] if it.get("mid")]
        d["found"] = len(found)
        d["not_found"] = [{"title": it["title"], "year": it["year"]} for it in j["items"] if not it.get("mid")][:300]
    return d


def apply(token, user_id, opts):
    j = _job(token, user_id)
    if j["status"] != "ready":
        raise ListImportError("Importen är inte klar än.")
    name = (opts.get("name") or j["name"] or "Importerad lista").strip()[:userlists.MAX_NAME]
    src = {"imdb": "IMDb", "letterboxd": "Letterboxd", "mdblist": "mdblist"}[j["source"]]
    desc = "Importerad från %s." % src
    lid = userlists.create(user_id, name, desc, shared=bool(opts.get("shared")))
    conn = db.connect()
    priv = lid - userlists.BASE
    now = int(time.time())
    rank, seen = 0, set()
    for it in j["items"]:
        mid = it.get("mid")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        rank += 1
        conn.execute("INSERT OR IGNORE INTO user_list_movies(list_id,movie_id,rank,added_at) VALUES(?,?,?,?)", (priv, mid, rank, now))
    conn.commit()
    _jobs.pop(token, None)
    return {"id": lid, "count": rank}

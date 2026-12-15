"""Svenska namn på de automatiska listorna.

* "Best comedy movies of the 1980s" -> "Bästa komedifilmerna från 1980-talet" (genrer översätts med en egen tabell).
* "Best movies about time travel" -> "Bästa filmerna om tidsresor". Nyckelorden kommer från TMDB och finns bara på
  engelska; om OPENAI_API_KEY finns översätts de en gång i bakgrunden (billigaste modellen) och sparas i databasen.
  Saknas en översättning visas "Bästa filmerna om <engelska ordet>".
Bara det som visas ändras – listorna i databasen behåller sina engelska namn.
"""
import asyncio
import logging
import os
import re
import time

from . import db

log = logging.getLogger("listsv")
_C = {"t": 0, "map": {}}

GENRE = {"action": "action", "adventure": "äventyrs", "animation": "animerade ", "comedy": "komedi", "crime": "kriminal",
         "documentary": "dokumentär", "drama": "drama", "family": "familje", "fantasy": "fantasy", "history": "historiska ",
         "horror": "skräck", "music": "musik", "mystery": "mysterie", "romance": "romantiska ", "science fiction": "sci-fi-",
         "thriller": "thriller", "war": "krigs", "western": "western", "tv movie": "tv-"}
_KW = re.compile(r"^Best movies about (.+)$")
_GD = re.compile(r"^Best (.+?) movies of the (\d{4})s$")


def ensure():
    db.connect().execute("CREATE TABLE IF NOT EXISTS keyword_sv (en TEXT PRIMARY KEY, sv TEXT NOT NULL)")


def _map():
    if time.time() - _C["t"] > 300:
        try:
            ensure()
            _C["map"] = dict(db.connect().execute("SELECT en, sv FROM keyword_sv").fetchall())
        except Exception:  # noqa: BLE001
            pass
        _C["t"] = time.time()
    return _C["map"]


def genre_word(g):
    g = g.lower()
    return GENRE.get(g, g + "-")


def name(en, kind=None):
    if not en:
        return en
    m = _GD.match(en)
    if m:
        return "Bästa %sfilmerna från %s-talet" % (genre_word(m.group(1)), m.group(2))
    m = _KW.match(en)
    if m:
        kw = m.group(1)
        return "Bästa filmerna om " + _map().get(kw.lower(), kw)
    if kind == "collection" and en.endswith(" Collection"):
        return en[:-len(" Collection")] + " – filmserie"
    return en


def description(en, kind=None):
    if not en:
        return en
    m = re.match(r"^Highly rated films tagged “(.+)”\.$", en)
    if m:
        return "Högt betygsatta filmer med taggen ”%s”." % _map().get(m.group(1).lower(), m.group(1))
    m = re.match(r"^Top-rated (.+?) films from (\d{4})–(\d{4})\.$", en)
    if m:
        return "Högst betygsatta %sfilmer från %s–%s." % (genre_word(m.group(1)), m.group(2), m.group(3))
    if en == "Every film in the series, in release order.":
        return "Alla filmer i serien, i premiärordning."
    return en


PROMPT = ("Du översätter filmnyckelord från TMDB till naturlig svenska. Varje översättning ska passa efter orden "
          "\"Bästa filmerna om …\" och vara kort (1–4 ord), med små bokstäver utom egennamn. Behåll egennamn, platser "
          "och etablerade lånord (t.ex. \"film noir\", \"slasher\"). Svara med JSON: {\"t\": {\"engelska\": \"svenska\", …}} "
          "med exakt samma engelska nycklar som du fick.")


async def translate_missing(batch=120):
    from . import fixer  # noqa: PLC0415  (fixer -> search -> serializers -> listsv)
    if not fixer.enabled():
        return 0
    ensure()
    conn = db.connect()
    have = _map()
    words = []
    for (n,) in conn.execute("SELECT name FROM lists WHERE kind='keyword' ORDER BY popularity DESC"):
        m = _KW.match(n or "")
        if m and m.group(1).lower() not in have and m.group(1).lower() not in words:
            words.append(m.group(1).lower())
    done = 0
    model = fixer.LANES["quick"]["model"]
    for i in range(0, len(words), batch):
        chunk = words[i:i + batch]
        try:
            res = await fixer._complete([{"role": "system", "content": PROMPT},  # noqa: SLF001
                                         {"role": "user", "content": "\n".join(chunk)}], model)
        except Exception as ex:  # noqa: BLE001
            log.warning("Översättning av listnamn avbröts: %s", ex)
            break
        t = res.get("t") if isinstance(res, dict) else None
        if not isinstance(t, dict):
            log.warning("Översättning av listnamn: oväntat svar")
            break
        rows = [(k.lower(), str(v).strip()[:80]) for k, v in t.items()
                if k.lower() in chunk and isinstance(v, str) and v.strip()]
        conn.executemany("INSERT OR REPLACE INTO keyword_sv(en, sv) VALUES (?,?)", rows)
        conn.commit()
        done += len(rows)
        _C["t"] = 0
        await asyncio.sleep(1)
    if done:
        log.info("Listnamn: %d nyckelord översatta till svenska", done)
    return done


async def loop():
    if os.environ.get("LIST_TRANSLATE", "on").lower() in ("0", "off", "false", "no"):
        return
    await asyncio.sleep(90)
    while True:
        try:
            await translate_missing()
        except Exception:  # noqa: BLE001
            log.exception("Listnamn")
        await asyncio.sleep(86400)

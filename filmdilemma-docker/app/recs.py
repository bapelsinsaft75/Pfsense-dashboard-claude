"""Rekommendationer utifrån personen ("För dig").

Två lägen: "seen" = bara det personen sett (betyg, sett på sidan och i Plex, tittarhistorik) och
"taste" = bara svaren i smaktestet (det man redan sett föreslås inte). Varje titel beskrivs med
genrer, nyckelord, regissör/manus, de största skådespelarna, filmserie, språk och årtionde. Profilen är den
viktade summan av det man sett och gillat (negativt för låga betyg). Kandidater poängsätts mot profilen,
plus "andra som sett samma saker som du såg också …" och lite för hur bra och populär titeln är.
"""
import math
import threading
import time
from collections import Counter, defaultdict

from . import db

TTL = 600
_cache = {}
_lock = threading.Lock()


MODES = ("seen", "taste")


def invalidate(user_id=None):
    with _lock:
        if user_id is None:
            _cache.clear()
        else:
            for m in MODES:
                _cache.pop((user_id, m), None)


def _features(conn, ids):
    """{id: set(features)} och {id: movies-rad}."""
    ids = list(set(ids))
    feats, rows = defaultdict(set), {}
    for i in range(0, len(ids), 500):
        ch = ids[i:i + 500]
        q = ",".join("?" * len(ch))
        for r in conn.execute(f"""SELECT id, title, year, genres, original_language, collection_id, vote_average,
                                  vote_count, popularity, poster_path, media_type FROM movies WHERE id IN ({q})""", ch):
            rows[r["id"]] = r
            f = feats[r["id"]]
            for g in db.jl(r["genres"]):
                f.add("g:" + g)
            if r["collection_id"]:
                f.add(f"c:{r['collection_id']}")
            if r["original_language"]:
                f.add("l:" + r["original_language"])
            if r["year"]:
                f.add(f"d:{r['year'] // 10}")
        for r in conn.execute(f"SELECT movie_id, keyword_id FROM movie_keywords WHERE movie_id IN ({q})", ch):
            feats[r[0]].add(f"k:{r[1]}")
        for r in conn.execute(f"""SELECT movie_id, person_id, role FROM movie_people WHERE movie_id IN ({q})
                                  AND (role IN ('director','writer') OR (role='actor' AND COALESCE(ord,99)<5))""", ch):
            feats[r[0]].add(("p:" if r[2] != "actor" else "a:") + str(r[1]))
    return feats, rows


_WEIGHT = {"g": 1.0, "k": 1.6, "p": 2.5, "a": 1.2, "c": 3.0, "l": 0.6, "d": 0.4}


def _idf(conn):
    """Hur ovanligt ett nyckelord/en person är (vanliga säger mindre om smaken). Cachas en timme."""
    with _lock:
        hit = _cache.get("__idf")
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
    n = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0] or 1
    df = {}
    for kid, c in conn.execute("SELECT keyword_id, COUNT(*) FROM movie_keywords GROUP BY keyword_id"):
        df[f"k:{kid}"] = c
    out = (n, df)
    with _lock:
        _cache["__idf"] = (time.time(), out)
    return out


def _fw(f, idf):
    n, df = idf
    w = _WEIGHT.get(f[0], 1.0)
    if f[0] == "k":
        w *= min(3.0, math.log(n / (1 + df.get(f, 1))) / 3)
    return w


def _taste_seeds(conn, user_id):
    """Smaktestets svar: ❤️ väger mest, 👍 mindre, 👎 negativt. 🤷 (inte sett) räknas inte."""
    w, why = {}, {}
    for r in conn.execute("SELECT movie_id, answer FROM taste_answers WHERE user_id=?", (user_id,)):
        v = {"love": 2.5, "like": 1.2, "dislike": -1.5}.get(r[1])
        if v:
            w[r[0]] = v
            why[r[0]] = "taste"
    hidden = {r[0] for r in conn.execute("SELECT movie_id FROM rec_hidden WHERE user_id=?", (user_id,))}
    return w, why, hidden


def _seeds(conn, user_id):
    """{lid: vikt} och {lid: varför} för det personen sett (betyg, sett, tittarhistorik) – inget annat."""
    w = defaultdict(float)
    why = {}
    now = time.time()
    for r in conn.execute("SELECT movie_id, rating FROM ratings WHERE user_id=?", (user_id,)):
        w[r[0]] += (r[1] - 5.5) / 1.5
        why[r[0]] = "liked" if r[1] >= 8 else ("rated" if r[1] >= 6 else "disliked")
    for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,)):
        w[r[0]] += 1.0
        why.setdefault(r[0], "seen")
    # Tittarhistorik (statistiken): mycket och nyligen sett väger mer
    accts = [f"u{user_id}"]
    pid = conn.execute("SELECT plex_id FROM users WHERE id=?", (user_id,)).fetchone()
    if pid and pid[0]:
        accts.append(f"p{pid[0]}")
    per = defaultdict(lambda: [0, 0])
    for r in conn.execute(f"SELECT lid, kind, viewed_at FROM watch_history WHERE lid IS NOT NULL AND acct IN "
                          f"({','.join('?' * len(accts))})", accts):
        p = per[r[0]]
        p[0] += 1 if r[1] == "movie" else 0.2
        p[1] = max(p[1], r[2])
    for lid, (n, last) in per.items():
        recent = 1.5 if now - last < 90 * 86400 else 1.0
        w[lid] += min(3.0, n) * recent
        why.setdefault(lid, "seen")
    # Pågående serier i Plex räknas som intresse
    for r in conn.execute("""SELECT p.tmdb_id FROM user_plex_watched u JOIN plex_items p ON p.rating_key=u.rating_key
                             WHERE u.user_id=? AND p.tmdb_id IS NOT NULL""", (user_id,)):
        if r[0] not in per:
            w[r[0]] += 1.0
            why.setdefault(r[0], "seen")
    hidden = {r[0] for r in conn.execute("SELECT movie_id FROM rec_hidden WHERE user_id=?", (user_id,))}
    for h in hidden:
        w[h] -= 1.0
    return {k: v for k, v in w.items() if v}, why, hidden


def _seen_by_users(conn):
    """{user_id: set(lid)} – för "andra som sett samma som du"."""
    amap = {}
    for r in conn.execute("SELECT id, plex_id FROM users"):
        amap[f"u{r[0]}"] = r[0]
        if r[1]:
            amap[f"p{r[1]}"] = r[0]
    out = defaultdict(set)
    for r in conn.execute("SELECT DISTINCT acct, lid FROM watch_history WHERE lid IS NOT NULL"):
        u = amap.get(r[0])
        if u:
            out[u].add(r[1])
    for r in conn.execute("SELECT user_id, movie_id FROM watched"):
        out[r[0]].add(r[1])
    return out


def _build(user_id, plex_ids, mode="seen"):
    conn = db.connect()
    if mode == "taste":
        seeds, why, hidden = _taste_seeds(conn, user_id)
        seen = {k for k, v in _seeds(conn, user_id)[0].items() if v}     # föreslå inte det man redan sett
    else:
        seeds, why, hidden = _seeds(conn, user_id)
        seen = set()
    pos = {k: v for k, v in seeds.items() if v > 0}
    idf = _idf(conn)
    plex_ids = set(plex_ids)

    # Smakprofil
    seed_feats, seed_rows = _features(conn, seeds.keys())
    prof = Counter()
    for lid, wt in seeds.items():
        fs = seed_feats.get(lid, ())
        if not fs:
            continue
        norm = 1 / math.sqrt(len(fs))
        for f in fs:
            prof[f] += wt * norm * _fw(f, idf)

    # Andra med liknande smak
    users = _seen_by_users(conn)
    mine = set(pos) if mode == "taste" else set(pos) | users.get(user_id, set())
    co = Counter()
    if mine:
        for u, s in users.items():
            if u == user_id or not s:
                continue
            ov = len(s & mine)
            if not ov:
                continue
            sim = ov / math.sqrt(len(s) * len(mine))
            for lid in s - mine:
                co[lid] += sim

    exclude = set(seeds) | hidden | seen
    # Kandidater: allt i Plex (som personen ser) + titlar utanför Plex som delar viktiga drag med profilen
    cand = set(plex_ids)
    top_k = [f[2:] for f, _ in sorted(((f, v) for f, v in prof.items() if f[0] == "k" and v > 0),
                                      key=lambda x: -x[1])[:25]]
    top_p = [f[2:] for f, _ in sorted(((f, v) for f, v in prof.items() if f[0] in "pa" and v > 0),
                                      key=lambda x: -x[1])[:25]]
    if top_k:
        cand |= {r[0] for r in conn.execute(
            f"SELECT DISTINCT movie_id FROM movie_keywords WHERE keyword_id IN ({','.join('?' * len(top_k))})", top_k)}
    if top_p:
        cand |= {r[0] for r in conn.execute(
            f"SELECT DISTINCT movie_id FROM movie_people WHERE person_id IN ({','.join('?' * len(top_p))})", top_p)}
    cand |= set(co)
    cand -= exclude
    feats, rows = _features(conn, cand)

    top_seeds = sorted(pos.items(), key=lambda x: -x[1])[:40]
    out = []
    for lid in cand:
        r = rows.get(lid)
        if not r:
            continue
        in_plex = lid in plex_ids
        if not in_plex and (r["vote_count"] or 0) < 150:
            continue
        fs = feats.get(lid, set())
        taste = sum(prof.get(f, 0) for f in fs) / math.sqrt(len(fs) or 1)
        quality = ((r["vote_average"] or 6) - 6.3) * 0.5 + math.log10(1 + (r["vote_count"] or 0)) * 0.15
        score = taste + co.get(lid, 0) * 3 + quality
        out.append([score, lid, in_plex, fs])
    out.sort(key=lambda x: -x[0])

    def reason(lid, fs):
        best, bw = None, 0
        for s, sw in top_seeds:
            sf = seed_feats.get(s)
            if not sf:
                continue
            shared = fs & sf
            v = sum(_fw(f, idf) for f in shared if f[0] in "kpac") + 0.3 * sum(1 for f in shared if f[0] == "g")
            v *= min(sw, 3)
            if v > bw:
                best, bw = s, v
        if best and bw >= 2.5:
            t = seed_rows[best]["title"]
            if why.get(best) == "taste":
                return f"För att du gillade {t} i smaktestet", best
            verb = {"liked": "du gillade", "rated": "du betygsatte"}.get(why.get(best), "du såg")
            return f"För att {verb} {t}", best
        if co.get(lid, 0) >= 0.3:
            return "Populärt bland dem som tittar som du", None
        return None, None

    sections = {"plex_movies": [], "plex_tv": [], "request": [], "all": []}
    for score, lid, in_plex, fs in out[:60]:        # "Hela TMDB/IMDb": bästa förslagen oavsett om de finns i Plex
        why_txt, because = reason(lid, fs)
        sections["all"].append({"id": lid, "score": round(score, 2), "reason": why_txt, "because": because, "in_plex": in_plex})
    for score, lid, in_plex, fs in out:
        key = ("plex_tv" if lid >= db.TV_OFFSET else "plex_movies") if in_plex else "request"
        if len(sections[key]) >= 24:
            if all(len(sections[k]) >= 24 for k in ("plex_movies", "plex_tv", "request")):
                break
            continue
        why_txt, because = reason(lid, fs)
        sections[key].append({"id": lid, "score": round(score, 2), "reason": why_txt, "because": because})
    return {"sections": sections, "seeds": len(pos), "cold": not pos}


def for_user(user_id, plex_ids, mode="seen"):
    mode = mode if mode in MODES else "seen"
    with _lock:
        hit = _cache.get((user_id, mode))
        if hit and time.time() - hit[0] < TTL:
            return hit[1]
    res = _build(user_id, plex_ids, mode)
    with _lock:
        _cache[(user_id, mode)] = (time.time(), res)
    return res


def popular(plex_ids, limit=24):
    """Utan smakprofil: det som setts mest på Filmkväll senaste 90 dagarna, sedan högst betyg i Plex."""
    conn = db.connect()
    since = int(time.time()) - 90 * 86400
    cnt = Counter()
    for r in conn.execute("SELECT lid, COUNT(DISTINCT acct) FROM watch_history WHERE lid IS NOT NULL AND viewed_at>=? "
                          "GROUP BY lid", (since,)):
        if r[0] in plex_ids:
            cnt[r[0]] = r[1]
    ids = [lid for lid, _ in cnt.most_common(limit)]
    if len(ids) < limit and plex_ids:
        q = ",".join("?" * len(plex_ids))
        ids += [r[0] for r in conn.execute(f"SELECT id FROM movies WHERE id IN ({q}) AND COALESCE(vote_count,0)>=200 "
                                           f"ORDER BY vote_average DESC LIMIT ?", list(plex_ids) + [limit * 2])
                if r[0] not in ids][:limit - len(ids)]
    return ids

"""SQLite-databas för den fristående Film Dilemma-kopian."""
import json
import os
import sqlite3
import threading

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "filmdilemma.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY,            -- TMDB-id
    title TEXT NOT NULL,
    original_title TEXT,
    original_language TEXT,
    year INTEGER,
    release_date TEXT,
    runtime INTEGER,
    overview TEXT,
    tagline TEXT,
    poster_path TEXT,
    backdrop_path TEXT,
    vote_average REAL,
    vote_count INTEGER,
    popularity REAL,
    imdb_id TEXT,
    genres TEXT,          -- JSON-lista med namn
    keywords TEXT,        -- JSON-lista med {id,name}
    languages TEXT,       -- JSON-lista med iso-koder
    countries TEXT,       -- JSON-lista med iso-koder
    directors TEXT,       -- JSON-lista med namn
    writers TEXT,
    composers TEXT,
    cinematographer TEXT,
    cast_json TEXT,       -- JSON-lista med {id,name,character,profile_path,order}
    trailer_key TEXT,
    collection_id INTEGER,
    collection_name TEXT,
    providers TEXT,       -- JSON {region: {link, flatrate:[..], rent:[..], buy:[..]}}
    budget INTEGER,
    revenue INTEGER,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_movies_pop ON movies(popularity DESC);
CREATE INDEX IF NOT EXISTS ix_movies_year ON movies(year);
CREATE INDEX IF NOT EXISTS ix_movies_vote ON movies(vote_average);
CREATE INDEX IF NOT EXISTS ix_movies_coll ON movies(collection_id);
-- Torrents/Plex-matchning slår upp på IMDb-id och titel: utan index gick hela tabellen igenom (sekunder)
CREATE INDEX IF NOT EXISTS ix_movies_imdb ON movies(imdb_id);
CREATE INDEX IF NOT EXISTS ix_movies_ltitle ON movies(lower(title));
CREATE INDEX IF NOT EXISTS ix_movies_lotitle ON movies(lower(original_title));

CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    profile_path TEXT
);
CREATE INDEX IF NOT EXISTS ix_people_name ON people(name);

CREATE TABLE IF NOT EXISTS movie_people (
    movie_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    role TEXT NOT NULL,          -- actor/director/writer/composer/cinematographer
    ord INTEGER,
    character TEXT,
    PRIMARY KEY (movie_id, person_id, role)
);
CREATE INDEX IF NOT EXISTS ix_mp_person ON movie_people(person_id, role);
CREATE INDEX IF NOT EXISTS ix_mp_role ON movie_people(role, person_id);

CREATE TABLE IF NOT EXISTS movie_keywords (
    movie_id INTEGER NOT NULL,
    keyword_id INTEGER NOT NULL,
    PRIMARY KEY (movie_id, keyword_id)
);
CREATE INDEX IF NOT EXISTS ix_mk_kw ON movie_keywords(keyword_id);
CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    kind TEXT,                 -- keyword / collection / genre-decade
    source_id INTEGER,
    popularity REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS list_movies (
    list_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    rank INTEGER,
    PRIMARY KEY (list_id, movie_id)
);
CREATE INDEX IF NOT EXISTS ix_lm_movie ON list_movies(movie_id);

CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY,
    name TEXT,
    logo_path TEXT,
    priority INTEGER
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plex_id INTEGER UNIQUE,
    username TEXT NOT NULL,
    email TEXT,
    thumb TEXT,
    is_admin INTEGER DEFAULT 0,
    plex_token TEXT,           -- användarens plex.tv-token (för sett-historik)
    server_token TEXT,         -- användarens token mot din Plex-server
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    last_login TEXT
);
CREATE TABLE IF NOT EXISTS refresh_tokens (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ratings (
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    rating REAL NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS watched (
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    source TEXT DEFAULT 'manual',   -- manual / plex
    watched_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS watchlist (
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    added_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS plex_library (
    tmdb_id INTEGER PRIMARY KEY,
    rating_key TEXT NOT NULL,
    title TEXT,
    year INTEGER,
    added_at INTEGER
);
CREATE TABLE IF NOT EXISTS admin_alerts (   -- varningar som visas som banners för administratörer
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    kind TEXT NOT NULL,            -- new_ip / locked / blocked_attempt
    user_id INTEGER,
    username TEXT,
    ident TEXT,
    ip TEXT,
    device TEXT,
    detail TEXT,
    dismissed_at INTEGER,
    dismissed_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_admin_alerts_open ON admin_alerts (dismissed_at, at);
CREATE TABLE IF NOT EXISTS blocklist (      -- blockerade IP-adresser, nät och e-postadresser
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,            -- ip / net / email
    value TEXT NOT NULL UNIQUE,
    reason TEXT,
    created_at INTEGER NOT NULL,
    created_by INTEGER,
    created_by_name TEXT,
    expires_at INTEGER,            -- NULL = för alltid
    hits INTEGER DEFAULT 0,
    last_hit INTEGER
);
CREATE TABLE IF NOT EXISTS request_shares (   -- önskemål som admin visar för en annan användare (under Mina)
    item_key TEXT NOT NULL,        -- req-<id> (önskningstjänsten) eller local-<id>
    user_id INTEGER NOT NULL,
    created_by INTEGER,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (item_key, user_id)
);
CREATE TABLE IF NOT EXISTS push_subs (      -- admins enheter som får push-notiser vid varningar
    endpoint TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT,
    created_at INTEGER,
    last_ok INTEGER
);
CREATE TABLE IF NOT EXISTS messages (     -- kontaktformuläret: meddelanden från användare till admin
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    username TEXT,
    category TEXT,
    body TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    read_at INTEGER,
    reply TEXT,
    replied_at INTEGER,
    reply_seen INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_user ON messages(user_id);
CREATE TABLE IF NOT EXISTS plex_links (   -- admin har kopplat en Plex-titel till en titel på sidan för hand
    rating_key TEXT PRIMARY KEY,
    tmdb_id INTEGER NOT NULL,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS plex_sections (
    key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    type TEXT NOT NULL,          -- movie / show
    item_count INTEGER
);
CREATE TABLE IF NOT EXISTS plex_items (
    section_key TEXT NOT NULL,
    rating_key TEXT NOT NULL,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    thumb TEXT,
    art TEXT,
    tmdb_id INTEGER,
    added_at INTEGER,
    episodes INTEGER,
    seasons INTEGER,
    summary TEXT,
    PRIMARY KEY (section_key, rating_key)
);
CREATE TABLE IF NOT EXISTS user_sections (
    user_id INTEGER NOT NULL,
    section_key TEXT NOT NULL,
    PRIMARY KEY (user_id, section_key)
);
CREATE TABLE IF NOT EXISTS user_plex_watched (
    user_id INTEGER NOT NULL,
    rating_key TEXT NOT NULL,
    viewed INTEGER,             -- sedda avsnitt (serier) eller 1 (film)
    total INTEGER,              -- antal avsnitt (serier) eller 1 (film)
    PRIMARY KEY (user_id, rating_key)
);
CREATE TABLE IF NOT EXISTS torrent_grabs (    -- nedladdningar från menyn Nytt
    item_id TEXT PRIMARY KEY,
    user_id INTEGER,
    title TEXT,
    kind TEXT,                     -- movie / tv
    qbit_hash TEXT,
    arr_kind TEXT,
    arr_id INTEGER,
    status TEXT,                   -- sent / failed
    detail TEXT,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    status TEXT DEFAULT 'pending',   -- pending / sent / available / failed
    detail TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS request_votes (      -- Mest önskat: "jag vill också se" på någon annans önskan
    movie_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (movie_id, user_id)
);
CREATE TABLE IF NOT EXISTS request_events (     -- egna händelser på Requests (t.ex. "Sökte igen")
    movie_id INTEGER NOT NULL,
    user_id INTEGER,
    kind TEXT NOT NULL,
    at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS removed_requests (   -- borttagna önskningar från e-postkonton (räknas mot veckogränsen)
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tmdb_find (
    ext_key TEXT PRIMARY KEY,     -- t.ex. imdb:tt0133093 eller tvdb:81189
    tmdb_id INTEGER,
    media TEXT                    -- movie / tv / NULL (hittades inte)
);
CREATE TABLE IF NOT EXISTS imdb_titles (       -- IMDb:s datafiler (filmer och serier med många röster)
    tconst TEXT PRIMARY KEY,      -- tt0133093
    kind TEXT,                    -- movie / tv
    title TEXT,
    original_title TEXT,
    sv_title TEXT,                -- svensk titel (title.akas, region SE)
    year INTEGER,
    runtime INTEGER,
    genres TEXT,                  -- ,Action,Sci-Fi,
    rating REAL,
    votes INTEGER
);
CREATE INDEX IF NOT EXISTS idx_imdb_kind_rating ON imdb_titles (kind, rating);
CREATE TABLE IF NOT EXISTS login_events (      -- inloggningslogg (lyckade och misslyckade)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    user_id INTEGER,
    ident TEXT,                   -- e-post eller Plex-namn
    method TEXT,                  -- email / plex
    ok INTEGER,
    reason TEXT,
    ip TEXT,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS idx_login_events_at ON login_events (at);
CREATE TABLE IF NOT EXISTS login_failures (    -- spärr per konto (e-post) efter för många fel
    key TEXT PRIMARY KEY,
    count INTEGER DEFAULT 0,
    level INTEGER DEFAULT 0,
    locked_until INTEGER DEFAULT 0,
    last_at INTEGER
);
CREATE TABLE IF NOT EXISTS user_progress (     -- tittarhistorik för e-postkonton (de har ingen egen Plex)
    user_id INTEGER NOT NULL,
    rating_key TEXT NOT NULL,     -- film eller avsnitt
    show_key TEXT,                -- serien (för avsnitt)
    season_key TEXT,              -- säsongen (för avsnitt)
    offset_ms INTEGER DEFAULT 0,
    duration INTEGER DEFAULT 0,
    watched INTEGER DEFAULT 0,
    updated_at INTEGER,
    PRIMARY KEY (user_id, rating_key)
);
CREATE TABLE IF NOT EXISTS user_subtitles (   -- egna undertexter som användaren laddat upp
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    rating_key TEXT NOT NULL,     -- Plex-id för filmen/avsnittet
    name TEXT NOT NULL,
    vtt TEXT NOT NULL,            -- WebVTT, tider från filmens början
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_user_subtitles ON user_subtitles (user_id, rating_key);
CREATE TABLE IF NOT EXISTS watch_history (    -- tittarhistorik för statistiken (från Plex och från sidan)
    acct TEXT NOT NULL,           -- p<plex-id> eller u<användar-id>
    rating_key TEXT NOT NULL,     -- film eller avsnitt (med serverprefix)
    kind TEXT NOT NULL,           -- movie / episode
    title TEXT,
    show_key TEXT,
    show_title TEXT,
    lid INTEGER,                  -- film/serie på sidan
    viewed_at INTEGER NOT NULL,
    duration_ms INTEGER,
    source TEXT,                  -- plex / site
    UNIQUE (acct, rating_key, viewed_at)
);
CREATE INDEX IF NOT EXISTS idx_watch_history_at ON watch_history (viewed_at);
CREATE TABLE IF NOT EXISTS lifecycle_flags (   -- Library lifecycle: titlar på hyllan "Försvinner snart"
    kind TEXT NOT NULL,           -- movie (Radarr-film) / episode (Sonarr-avsnittsfil)
    item_id INTEGER NOT NULL,     -- Radarr movie id / Sonarr episodefile id
    series_id INTEGER,            -- Sonarr series id för avsnitt
    file_id INTEGER,
    title TEXT,
    reason TEXT,
    lid INTEGER,                  -- film/serie på sidan (länk och affisch)
    flagged_at INTEGER NOT NULL,
    due_at INTEGER NOT NULL,
    PRIMARY KEY (kind, item_id)
);
CREATE TABLE IF NOT EXISTS lifecycle_keeps (   -- Behåll: film (Radarr id) eller hel serie (Sonarr id)
    kind TEXT NOT NULL,           -- movie / series
    item_id INTEGER NOT NULL,
    title TEXT,
    kept_by TEXT,
    kept_at INTEGER,
    PRIMARY KEY (kind, item_id)
);
CREATE TABLE IF NOT EXISTS plex_episodes (     -- avsnittens säsong/nummer (för att para tittarhistorik med Sonarr)
    rating_key TEXT PRIMARY KEY,
    show_key TEXT,
    season INTEGER,
    episode INTEGER
);
CREATE INDEX IF NOT EXISTS idx_plex_episodes_show ON plex_episodes (show_key);
CREATE TABLE IF NOT EXISTS stream_sessions (   -- pågående uppspelningar i Plex, lästa varje minut (för statistiken)
    id TEXT PRIMARY KEY,          -- server + sessions-id + titel-id
    acct TEXT NOT NULL,           -- p<plex-id>
    user_name TEXT,
    rating_key TEXT NOT NULL,
    show_key TEXT,
    kind TEXT,
    title TEXT,
    show_title TEXT,
    started INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    platform TEXT,
    player TEXT,
    product TEXT,
    decision TEXT,                -- direct / copy / transcode
    src_res TEXT,
    stream_res TEXT,
    bandwidth INTEGER,            -- kbit/s
    location TEXT,                -- lan / wan
    view_offset INTEGER,
    duration INTEGER
);
CREATE INDEX IF NOT EXISTS idx_stream_sessions_seen ON stream_sessions (last_seen);
CREATE TABLE IF NOT EXISTS stream_samples (    -- antal samtidiga strömmar vid varje avläsning (bara när något spelas)
    at INTEGER PRIMARY KEY,
    streams INTEGER NOT NULL,
    transcodes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS site_plays (        -- uppspelningar som startats på sidan
    user_id INTEGER NOT NULL,
    rating_key TEXT NOT NULL,
    at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_site_plays_at ON site_plays (at);
CREATE TABLE IF NOT EXISTS plex_durations (
    rating_key TEXT PRIMARY KEY,
    duration INTEGER
);
CREATE TABLE IF NOT EXISTS rec_hidden (        -- "Inte intresserad" i För dig
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    created_at INTEGER,
    PRIMARY KEY (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS swipe_sessions (    -- gemensamt filmval
    code TEXT PRIMARY KEY,
    created_by INTEGER,
    created_at INTEGER,
    source TEXT,                  -- plex / all
    media TEXT,                   -- movie / tv / both
    genres TEXT,
    deck TEXT                     -- JSON-lista med titlar
);
CREATE TABLE IF NOT EXISTS swipe_members (
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    joined_at INTEGER,
    PRIMARY KEY (code, user_id)
);
CREATE TABLE IF NOT EXISTS swipe_invites (     -- inbokade filmkvällar: vem som bjudits in och vad de svarat
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    invited_at INTEGER,
    rsvp TEXT,                    -- yes / maybe / no (NULL = inte svarat)
    PRIMARY KEY (code, user_id)
);
CREATE TABLE IF NOT EXISTS swipe_votes (
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    vote INTEGER,
    at INTEGER,
    PRIMARY KEY (code, user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS cal_cache (         -- kalendern: avsnitt och releasedatum från TMDB
    lid INTEGER PRIMARY KEY,
    data TEXT,
    fetched_at INTEGER
);
CREATE TABLE IF NOT EXISTS auto_requests (     -- önska filmen automatiskt när den släpps digitalt
    user_id INTEGER NOT NULL,
    movie_id INTEGER NOT NULL,
    created_at INTEGER,
    done_at INTEGER,
    result TEXT,
    PRIMARY KEY (user_id, movie_id)
);
CREATE TABLE IF NOT EXISTS mfa_challenges (   -- tvåstegsverifiering: kod som mejlats vid inloggning
    id_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    code_hash TEXT NOT NULL,
    created_at INTEGER,
    expires_at INTEGER,
    tries INTEGER DEFAULT 0,
    sends INTEGER DEFAULT 1,
    last_sent INTEGER,
    used INTEGER DEFAULT 0,
    remember INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS mfa_trusted (      -- enheter som slipper koden i 30 dagar
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at INTEGER,
    expires_at INTEGER
);
CREATE TABLE IF NOT EXISTS invites (          -- inbjudningslänkar för nya e-postkonton
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT UNIQUE NOT NULL,           -- sha256 av länkens nyckel (själva nyckeln sparas inte)
    created_by INTEGER,
    created_at INTEGER,
    expires_at INTEGER,
    name TEXT,
    email TEXT,
    perms TEXT,                                -- {"sections": [...]|null, "movies":0/1, "tv":0/1, "per_week":3}
    sent_at INTEGER,
    used_at INTEGER,
    used_by INTEGER,
    revoked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

_local = threading.local()


def connect():
    """En anslutning per tråd."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=OFF")
        _local.conn = conn
    return conn


MIGRATIONS = [("users", "server_token2", "TEXT"), ("plex_items", "art", "TEXT"), ("plex_items", "imdb_id", "TEXT"), ("plex_items", "tvdb_id", "TEXT"),
              ("movies", "media_type", "TEXT DEFAULT 'movie'"), ("requests", "media_type", "TEXT DEFAULT 'movie'"),
              ("requests", "seerr_id", "INTEGER"), ("requests", "updated_at", "TEXT"),
              ("users", "disabled", "INTEGER DEFAULT 0"), ("users", "verified_at", "INTEGER"),
              ("users", "auth", "TEXT DEFAULT 'plex'"), ("users", "password_hash", "TEXT"),
              ("users", "local_sections", "TEXT"), ("users", "created_by", "INTEGER"),
              ("users", "must_change_password", "INTEGER DEFAULT 0"),
              ("refresh_tokens", "sid", "TEXT"), ("refresh_tokens", "created_at", "INTEGER"),
              ("refresh_tokens", "last_used", "INTEGER"), ("refresh_tokens", "ip", "TEXT"),
              ("refresh_tokens", "user_agent", "TEXT"),
              ("users", "torrent", "INTEGER DEFAULT 0"), ("users", "plex_coll", "INTEGER DEFAULT 0"),
              ("users", "req_movies", "INTEGER DEFAULT 0"), ("users", "req_tv", "INTEGER DEFAULT 0"),
              ("users", "req_week_limit", "INTEGER DEFAULT 3"), ("users", "tour_seen", "INTEGER DEFAULT 0"),
              ("requests", "notified_at", "INTEGER"), ("users", "notify_ready", "INTEGER DEFAULT 1"),
              ("messages", "movie_id", "INTEGER"), ("messages", "rating_key", "TEXT"), ("messages", "title", "TEXT"),
              ("messages", "problem", "TEXT"), ("messages", "status", "TEXT"), ("messages", "grab_id", "TEXT"), ("messages", "request_key", "TEXT"),
              ("requests", "backend", "TEXT"), ("movies", "tvdb_id", "INTEGER"), ("requests", "arr_id", "INTEGER"),
              ("users", "plex_owner", "INTEGER DEFAULT 0"), ("users", "admin_granted", "INTEGER DEFAULT 0"),
              ("users", "site_perms", "INTEGER DEFAULT 0"),
              ("users", "blocked", "INTEGER DEFAULT 0"), ("users", "blocked_at", "INTEGER"),
              ("users", "blocked_reason", "TEXT"), ("users", "plex_missing", "INTEGER DEFAULT 0"),
              ("users", "news_email", "INTEGER DEFAULT 0"), ("users", "news_push", "INTEGER DEFAULT 0"),
              ("users", "news_prompted", "INTEGER DEFAULT 0"), ("users", "mfa_email", "INTEGER DEFAULT 0"), ("refresh_tokens", "remember", "INTEGER DEFAULT 1"), ("mfa_challenges", "remember", "INTEGER DEFAULT 1"),
              ("swipe_sessions", "title", "TEXT"), ("swipe_sessions", "starts_at", "INTEGER"),
              ("swipe_sessions", "closes_at", "INTEGER"), ("swipe_sessions", "winner", "INTEGER"),
              ("swipe_sessions", "status", "TEXT"), ("swipe_sessions", "pushed", "TEXT"),
              ("watch_history", "platform", "TEXT"), ("watch_history", "player", "TEXT"),
              ("watch_history", "decision", "TEXT"), ("watch_history", "started_at", "INTEGER"),
              ("watch_history", "location", "TEXT")]

# Serier lagras i samma tabell som filmer med id = TV_OFFSET + TMDB:s serie-id (så att id:n inte krockar)
TV_OFFSET = 1_000_000_000


def init():
    conn = connect()
    conn.executescript(SCHEMA)
    for table, column, ctype in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ctype}")
            if (table, column) == ("users", "tour_seen"):
                # Guiden visas bara för den som loggar in för första gången – inte för dem som redan använt sidan
                conn.execute("UPDATE users SET tour_seen=1 WHERE last_login IS NOT NULL")
            if (table, column) == ("users", "blocked"):
                # Avstängda e-postkonton blir blockerade (samma sak, nu med en gemensam spärr för alla konton)
                conn.execute("UPDATE users SET blocked=1, disabled=0 WHERE disabled=1 AND auth='local'")
    # Plex-konton som redan är admin utan att ha fått det tilldelat är serverns ägare (gällde före admin_granted)
    conn.execute("""UPDATE users SET plex_owner=1 WHERE COALESCE(auth,'plex')='plex' AND is_admin=1
                    AND COALESCE(admin_granted,0)=0 AND COALESCE(plex_owner,0)=0""")
    # Plex-konton: admin = serverns ägare eller den som administratören gjort till admin här (admin_granted)
    conn.execute("""UPDATE users SET is_admin=1 WHERE COALESCE(auth,'plex')='plex'
                    AND (COALESCE(plex_owner,0)=1 OR COALESCE(admin_granted,0)=1) AND is_admin=0""")
    conn.commit()


def jl(value, default=None):
    """Läs ett JSON-fält."""
    if value is None or value == "":
        return [] if default is None else default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return [] if default is None else default


def get_meta(key, default=None):
    row = connect().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(key, value):
    conn = connect()
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))
    conn.commit()

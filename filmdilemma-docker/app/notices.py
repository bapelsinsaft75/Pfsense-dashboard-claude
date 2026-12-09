"""Notiser till användare: när en önskad film/serie finns i Plex."""
import asyncio
import logging
import time

from . import db, wanted, webpush

log = logging.getLogger("app.notices")


def _recipients(conn, r):
    """Den som önskade, de som röstat på titeln och de som admin visat önskan för (om de vill ha notiser)."""
    keys = [f"local-{r['id']}"] + ([f"req-{r['seerr_id']}"] if r["seerr_id"] else [])
    ids = {r["user_id"]} | set(wanted.voters(conn, r["movie_id"]))
    ids |= {x[0] for x in conn.execute(f"SELECT user_id FROM request_shares WHERE item_key IN ({','.join('?' * len(keys))})",
                                       keys)}
    if not ids:
        return []
    return [x[0] for x in conn.execute(f"SELECT id FROM users WHERE id IN ({','.join('?' * len(ids))}) "
                                       "AND COALESCE(notify_ready,1)=1", sorted(ids))]


async def notify_ready():
    """Skickar "finns nu i Plex" för önskningar som blivit tillgängliga sedan förra gången."""
    conn = db.connect()
    now = int(time.time())
    if not db.get_meta("ready_notify_init"):
        # Första gången: det som redan finns räknas som meddelat (ingen flod av gamla notiser)
        conn.execute("UPDATE requests SET notified_at=? WHERE status='available' AND notified_at IS NULL", (now,))
        conn.commit()
        db.set_meta("ready_notify_init", now)
        return 0
    rows = conn.execute("""SELECT r.*, m.title, m.year, m.media_type mt FROM requests r LEFT JOIN movies m ON m.id=r.movie_id
                           WHERE r.status='available' AND r.notified_at IS NULL""").fetchall()
    sent = 0
    for r in rows:
        conn.execute("UPDATE requests SET notified_at=? WHERE id=?", (now, r["id"]))
        conn.commit()
        users = _recipients(conn, r)
        wanted.clear(conn, r["movie_id"])       # rösterna har gjort sitt när titeln finns i Plex
        conn.commit()
        if not users or not r["title"]:
            continue
        what = "Serien" if (r["mt"] == "tv" or r["movie_id"] >= db.TV_OFFSET) else "Filmen"
        title = f"🎬 {r['title']} finns nu i Plex"
        body = f"{what} du önskade går att se nu. Tryck för att öppna."
        try:
            sent += await webpush.notify_users(users, title, body, f"/movies/{r['movie_id']}", f"ready-{r['movie_id']}")
        except Exception as e:  # noqa: BLE001
            log.warning("Notis om %s kunde inte skickas: %s", r["title"], e)
    if rows:
        log.info("Notiser om tillgängliga önskningar: %d titlar, %d enheter", len(rows), sent)
    return sent


async def loop():
    await asyncio.sleep(20)
    while True:
        try:
            await notify_ready()
        except Exception as e:  # noqa: BLE001
            log.warning("Notiser om önskningar misslyckades: %s", e)
        await asyncio.sleep(60)

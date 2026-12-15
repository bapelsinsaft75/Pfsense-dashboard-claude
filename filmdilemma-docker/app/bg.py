"""Hjälp för att köra databasarbete utanför appens event loop, och för att starta bakgrundsjobb
oavsett om koden körs i event loopen eller i en arbetstråd (threadpool)."""
import asyncio
import functools
import logging

from starlette.concurrency import run_in_threadpool

from . import db

log = logging.getLogger("app")

MAIN_LOOP = None      # appens event loop (sätts vid start)


def set_main_loop():
    global MAIN_LOOP
    MAIN_LOOP = asyncio.get_running_loop()


def spawn(coro):
    """Startar ett asynkront jobb i bakgrunden. Från en arbetstråd hamnar det i appens event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        return loop.create_task(coro)
    if MAIN_LOOP is not None and MAIN_LOOP.is_running():
        return asyncio.run_coroutine_threadsafe(coro, MAIN_LOOP)
    coro.close()
    return None


def _finish_tx():
    """Arbetstrådar har en egen databasanslutning. En skrivning som inte committats skulle hålla
    skrivlåset för alla andra, så den committas här (i event loopen committades den av nästa commit)."""
    conn = getattr(db._local, "conn", None)
    if conn is not None and conn.in_transaction:
        try:
            conn.commit()
        except Exception:  # noqa: BLE001
            log.exception("Commit efter anrop i arbetstråd misslyckades")
            conn.rollback()


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    finally:
        _finish_tx()


async def run_db(fn, *args, **kwargs):
    """Kör en vanlig (blockerande) funktion med databasanrop i en arbetstråd."""
    return await run_in_threadpool(_call, fn, *args, **kwargs)


async def run_isolated(coro_fn, *args, **kwargs):
    """Kör ett asynkront jobb som skriver mycket i databasen (t.ex. TMDB-import) i en egen tråd med egen
    event loop och databasanslutning, så att ett skrivlås aldrig får appens event loop att stå still."""
    return await asyncio.to_thread(lambda: _call(asyncio.run, coro_fn(*args, **kwargs)))


async def _prefetch_body(request):
    body = {}
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
    request.state.fd_body = body


def body_sync(request):
    """JSON-kroppen för endpoints som körs i arbetstråd (läst i förväg av threaded())."""
    return getattr(request.state, "fd_body", {})


def threaded(fn):
    """Gör en vanlig (synkron) endpoint asynkron: kroppen läses i event loopen, resten körs i en arbetstråd."""
    @functools.wraps(fn)
    async def handler(request):
        await _prefetch_body(request)
        return await run_db(fn, request)
    return handler

"""Skickar e-post via SMTP (inbjudningar och veckobrevet)."""
import asyncio
import email.utils
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage

from . import config

log = logging.getLogger("filmdilemma.mail")


def configured():
    return bool(config.SMTP_HOST and (config.SMTP_FROM or config.SMTP_USERNAME))


def _sender():
    return config.SMTP_FROM or config.SMTP_USERNAME


def _port():
    if config.SMTP_PORT:
        return config.SMTP_PORT
    return {"ssl": 465, "none": 25}.get(config.SMTP_SECURITY, 587)


def _connect():
    ctx = ssl.create_default_context()
    if config.SMTP_SECURITY == "ssl":
        s = smtplib.SMTP_SSL(config.SMTP_HOST, _port(), timeout=20, context=ctx)
    else:
        s = smtplib.SMTP(config.SMTP_HOST, _port(), timeout=20)
        s.ehlo()
        if config.SMTP_SECURITY != "none":
            s.starttls(context=ctx)
            s.ehlo()
    if config.SMTP_USERNAME:
        s.login(config.SMTP_USERNAME, config.SMTP_PASSWORD)
    return s


def _message(to, subject, text, html=None):
    m = EmailMessage()
    m["From"] = email.utils.formataddr(("Filmkväll", _sender()))
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = email.utils.formatdate(localtime=True)
    m["Message-ID"] = email.utils.make_msgid(domain=(_sender().split("@")[-1] or "filmkvall"))
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    return m


def send_sync(to, subject, text, html=None):
    if not configured():
        raise RuntimeError("E-post är inte inställt (SMTP_HOST och SMTP_FROM).")
    s = _connect()
    try:
        s.send_message(_message(to, subject, text, html))
    finally:
        try:
            s.quit()
        except Exception:  # noqa: BLE001
            pass


async def send(to, subject, text, html=None):
    await asyncio.to_thread(send_sync, to, subject, text, html)


def send_many_sync(msgs):
    """msgs = [(to, subject, text, html)]. En anslutning för alla. Returnerar antal skickade."""
    if not msgs:
        return 0
    s = _connect()
    n = 0
    try:
        for to, subject, text, html in msgs:
            try:
                s.send_message(_message(to, subject, text, html))
                n += 1
            except smtplib.SMTPException as ex:
                log.warning("E-post till en mottagare misslyckades: %s", ex)
    finally:
        try:
            s.quit()
        except Exception:  # noqa: BLE001
            pass
    return n


async def test():
    r = {"service": "smtp", "url": f"{config.SMTP_HOST}:{_port()}" if config.SMTP_HOST else None,
         "configured": configured(), "ok": False, "message": "", "details": [], "hint": None, "ms": None}
    if not r["configured"]:
        r["message"] = "E-post är inte inställt. Behövs bara om inbjudningar och veckobrevet ska kunna skickas med e-post."
        r["hint"] = "Sätt SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD och SMTP_FROM i Unraid och tryck Apply."
        return r
    t0 = time.monotonic()

    def run():
        s = _connect()
        try:
            s.noop()
        finally:
            s.quit()
    try:
        await asyncio.wait_for(asyncio.to_thread(run), 30)
        r["ms"] = round((time.monotonic() - t0) * 1000)
        r["ok"] = True
        r["message"] = "Inloggningen mot e-postservern fungerar."
        r["details"].append(f"Avsändare: {_sender()} · {config.SMTP_SECURITY.upper()}")
    except smtplib.SMTPAuthenticationError:
        r["message"] = "E-postservern nås, men användarnamn eller lösenord godkänns inte."
        r["hint"] = "Gmail och Outlook kräver ett app-lösenord (inte det vanliga lösenordet)."
    except Exception as ex:  # noqa: BLE001
        r["message"] = f"Kunde inte ansluta till e-postservern: {ex}"
        r["hint"] = "Kontrollera SMTP_HOST, SMTP_PORT och SMTP_SECURITY (starttls för 587, ssl för 465)."
    return r

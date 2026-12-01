"""SMS-larm. Två sätt:

* via en egen SMS-tjänst (sms-tjanst): POST {SMS_URL}/api/send med Authorization: Bearer {SMS_TOKEN}.
  Tjänsten skickar via 46elks, sparar historik och har egen avsändarlista och dagsgräns.
* direkt till 46elks (https://46elks.se): POST https://api.46elks.com/a1/sms med API-användare och lösenord.
"""
from __future__ import annotations

import logging
import re
import threading
import time

import httpx

from .config import Config

log = logging.getLogger("sms")
API = "https://api.46elks.com/a1/sms"
NUMBER_RE = re.compile(r"^\+[1-9]\d{7,14}$")


def normalize_number(raw: str) -> str:
    """07012345678 / 0046701234567 / +46 70-123 45 67 → +46701234567"""
    n = re.sub(r"[\s\-()]", "", str(raw or ""))
    if n.startswith("00"):
        n = "+" + n[2:]
    elif n.startswith("0"):
        n = "+46" + n[1:]
    if not NUMBER_RE.match(n):
        raise ValueError(f"Ogiltigt telefonnummer: {raw or '(tomt)'}")
    return n


def short(text: str, limit: int = 160) -> str:
    """Ryms i ett SMS: kortas med … om det behövs."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Sms:
    def __init__(self, cfg: Config) -> None:
        self.url = cfg.sms_url
        self.token = cfg.sms_token
        self.user = cfg.elks_user
        self.password = cfg.elks_password
        self.via_service = bool(self.url and self.token)
        raw = (cfg.sms_from or "").strip()
        if self.via_service:
            # tjänsten har en egen lista över avsändare; tomt = dess standardavsändare
            self.sender = raw
        else:
            # 46elks: högst 11 tecken a–z/0–9, eller ett telefonnummer
            self.sender = raw if raw.startswith("+") else (re.sub(r"[^A-Za-z0-9]", "", raw) or "Natverket")[:11]
        self.dry_run = cfg.sms_dry_run
        self.status = {"enabled": self.configured, "ok": False, "error": None, "last": None}
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return self.via_service or bool(self.user and self.password)

    @property
    def backend(self) -> str:
        return "service" if self.via_service else "46elks" if self.configured else "none"

    def health(self) -> dict:
        """För inställningssidan: svarar SMS-tjänsten, och är den i testläge?"""
        if not self.via_service:
            return {"ok": self.configured, "dry_run": self.dry_run}
        try:
            r = httpx.get(f"{self.url}/health", timeout=4)
            j = r.json() if r.status_code < 400 else {}
            return {"ok": r.status_code < 400, "dry_run": bool(j.get("dry_run")),
                    "error": None if r.status_code < 400 else f"svarade {r.status_code}"}
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "dry_run": None, "error": f"svarar inte ({exc.__class__.__name__})"}

    def _send_service(self, msg: str, to: list[str]) -> None:
        body = {"to": to, "message": msg}
        if self.sender:
            body["from"] = self.sender
        try:
            r = httpx.post(f"{self.url}/api/send", json=body, headers={"Authorization": f"Bearer {self.token}"}, timeout=30)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Kan inte nå SMS-tjänsten på {self.url} ({exc.__class__.__name__}).") from exc
        try:
            j = r.json()
        except ValueError:
            j = {}
        if r.status_code == 401:
            raise RuntimeError("SMS-tjänsten nekade åtkomst – kontrollera SMS_TOKEN (API_TOKEN i SMS-tjänstens .env).")
        if r.status_code == 207:
            bad = [f"{x.get('to')}: {x.get('error')}" for x in j.get("results", []) if not x.get("ok")]
            raise RuntimeError("Några SMS gick inte iväg: " + "; ".join(bad))
        if r.status_code >= 400:
            raise RuntimeError(f"SMS-tjänsten svarade {r.status_code}: {j.get('error') or r.text[:150]}")

    def send(self, text: str, to: list[str]) -> None:
        if not self.configured:
            raise RuntimeError("SMS är inte konfigurerat (SMS_URL och SMS_TOKEN, eller ELKS_API_USER och ELKS_API_PASSWORD).")
        if not to:
            raise RuntimeError("Det finns inget telefonnummer. Lägg till ett under Inställningar → Aviseringar.")
        msg = short(text)
        if self.via_service:
            with self._lock:
                try:
                    self._send_service(msg, to)
                except RuntimeError as exc:
                    self.status.update(ok=False, error=str(exc))
                    raise
            self.status.update(ok=True, error=None, last=time.time())
            log.info("Skickade SMS via SMS-tjänsten till %d nummer: %s", len(to), msg)
            return
        errors = []
        with self._lock:
            for number in to:
                data = {"from": self.sender, "to": number, "message": msg}
                if self.dry_run:
                    data["dryrun"] = "yes"
                try:
                    r = httpx.post(API, data=data, auth=(self.user, self.password), timeout=20)
                except httpx.HTTPError as exc:
                    errors.append(f"kunde inte nå 46elks ({exc.__class__.__name__})")
                    continue
                if r.status_code == 401:
                    errors.append("46elks nekade inloggningen – kontrollera API-användare och lösenord")
                elif r.status_code >= 400:
                    errors.append(f"46elks svarade {r.status_code} för {number}: {r.text[:120]}")
        if errors:
            self.status.update(ok=False, error="; ".join(dict.fromkeys(errors)))
            raise RuntimeError(f"SMS: {self.status['error']}")
        self.status.update(ok=True, error=None, last=time.time())
        log.info("Skickade SMS till %d nummer: %s", len(to), msg)

    def send_background(self, text: str, to: list[str]) -> None:
        if not self.configured or not to:
            return

        def run():
            try:
                self.send(text, to)
            except RuntimeError as exc:
                log.warning("%s", exc)

        threading.Thread(target=run, daemon=True).start()

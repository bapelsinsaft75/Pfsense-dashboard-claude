"""SMS via 46elks (https://46elks.se): POST https://api.46elks.com/a1/sms med API-användare och lösenord."""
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
        self.user = cfg.elks_user
        self.password = cfg.elks_password
        # avsändare: högst 11 tecken a–z/0–9, eller ett telefonnummer
        sender = re.sub(r"[^A-Za-z0-9]", "", cfg.sms_from or "") if not str(cfg.sms_from or "").startswith("+") else cfg.sms_from
        self.sender = (sender or "Natverket")[:11] if not str(sender).startswith("+") else sender
        self.dry_run = cfg.sms_dry_run
        self.status = {"enabled": self.configured, "ok": False, "error": None, "last": None}
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.user and self.password)

    def send(self, text: str, to: list[str]) -> None:
        if not self.configured:
            raise RuntimeError("SMS är inte konfigurerat (ELKS_API_USER och ELKS_API_PASSWORD krävs).")
        if not to:
            raise RuntimeError("Det finns inget telefonnummer. Lägg till ett under Inställningar → Aviseringar.")
        msg = short(text)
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

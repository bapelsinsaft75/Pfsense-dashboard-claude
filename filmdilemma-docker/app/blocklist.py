"""Blockerade IP-adresser, nät och e-postadresser (styrs av admin under Användare → Blockerat).

En blockerad IP-adress eller ett blockerat nät stoppas från hela sidan (403). En blockerad e-postadress
kan inte logga in (e-post eller Plex-konto med den adressen) och befintliga sessioner räknas som utloggade.
Hemmanät, privata nät, betrodda proxyer och adminens egen adress kan aldrig blockeras."""
import ipaddress
import re
import time

from . import config, db, security

_cache = None          # (nät-lista [(id, network, expires)], {email: (id, expires)})
_pending = {}          # id -> antal stoppade försök som inte skrivits till databasen än
_last_flush = 0
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _load():
    global _cache
    if _cache is None:
        nets, emails = [], {}
        for r in db.connect().execute("SELECT id, kind, value, expires_at FROM blocklist"):
            if r["kind"] == "email":
                emails[r["value"]] = (r["id"], r["expires_at"])
            else:
                try:
                    nets.append((r["id"], ipaddress.ip_network(r["value"], strict=False), r["expires_at"]))
                except ValueError:
                    pass
        _cache = (nets, emails)
    return _cache


def invalidate():
    global _cache
    _cache = None


def _alive(exp):
    return not exp or exp > time.time()


def check_ip(ip):
    """Id för blockeringen som träffar adressen, annars None."""
    if not ip:
        return None
    nets = _load()[0]
    if not nets:
        return None
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    for bid, n, exp in nets:
        if a.version == n.version and a in n and _alive(exp):
            return bid
    return None


def check_email(email):
    if not email:
        return None
    hit = _load()[1].get(str(email).strip().lower())
    return hit[0] if hit and _alive(hit[1]) else None


def hit(bid):
    """Räknar ett stoppat försök (skrivs till databasen högst var 10:e sekund)."""
    global _last_flush
    if not bid:
        return
    _pending[bid] = _pending.get(bid, 0) + 1
    now = int(time.time())
    if now - _last_flush >= 10:
        flush(now)


def flush(now=None):
    global _last_flush
    now = now or int(time.time())
    _last_flush = now
    if not _pending:
        return
    items = list(_pending.items())
    _pending.clear()
    conn = db.connect()
    for bid, n in items:
        conn.execute("UPDATE blocklist SET hits=COALESCE(hits,0)+?, last_hit=? WHERE id=?", (n, now, bid))
    conn.commit()


# ---------- Skydd mot att låsa ute sig själv ----------

def _protected_nets():
    out = []
    for part in security._PRIVATE.split(","):
        out.append(ipaddress.ip_network(part, strict=False))
    out += [ipaddress.ip_network("169.254.0.0/16"), ipaddress.ip_network("fe80::/10"),
            ipaddress.ip_network("0.0.0.0/32"), ipaddress.ip_network("::/128")]
    raw = config.ADMIN_NETWORKS.strip().lower()
    if raw not in ("any", "*", "all"):
        for part in raw.split(","):
            try:
                out.append(ipaddress.ip_network(part.strip(), strict=False))
            except ValueError:
                pass
    for part in (config.TRUSTED_PROXIES or "").split(","):
        try:
            out.append(ipaddress.ip_network(part.strip(), strict=False))
        except ValueError:
            pass
    return out


def is_protected(ip):
    """Hemmanät/VPN, privata adresser och proxyer – kan inte blockeras."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a.version == n.version and a in n for n in _protected_nets())


def suggest_net(ip):
    """Nätet runt en adress (IPv4 /16, IPv6 /48) som förslag i blockera-rutan."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    return str(ipaddress.ip_network(f"{a}/{16 if a.version == 4 else 48}", strict=False))


def parse(value, my_ip=None):
    """Tolkar admins inmatning → (kind, normaliserat värde). Kastar ValueError med svensk förklaring."""
    v = str(value or "").strip()
    if not v:
        raise ValueError("Skriv en IP-adress, ett nät eller en e-postadress.")
    if "@" in v:
        v = v.lower()
        if not EMAIL_RE.match(v) or len(v) > 200:
            raise ValueError("Ogiltig e-postadress.")
        return "email", v
    try:
        net = ipaddress.ip_network(v, strict=False)
    except ValueError:
        raise ValueError("Ogiltig IP-adress eller nät (t.ex. 1.2.3.4 eller 1.2.0.0/16).") from None
    single = net.num_addresses == 1
    if single and net.version == 6 and net.network_address.ipv4_mapped:
        net = ipaddress.ip_network(str(net.network_address.ipv4_mapped))
    if not single and net.prefixlen < (8 if net.version == 4 else 32):
        raise ValueError("Nätet är för stort. Minst /8 för IPv4 och /32 för IPv6.")
    for p in _protected_nets():
        if p.version == net.version and net.overlaps(p):
            raise ValueError("Det här är hemmanätet, ett privat nät eller proxyn och kan inte blockeras.")
    if my_ip:
        try:
            me = ipaddress.ip_address(my_ip)
            if me.version == net.version and me in net:
                raise ValueError("Det här är din egen adress – du skulle låsa ute dig själv.")
        except ValueError as e:
            if "egen adress" in str(e):
                raise
    return ("ip", str(net.network_address)) if single else ("net", str(net))


def add(value, reason, days, admin, my_ip=None):
    kind, val = parse(value, my_ip)
    if kind == "email":
        row = db.connect().execute("SELECT is_admin FROM users WHERE lower(email)=? AND is_admin=1", (val,)).fetchone()
        if row:
            raise ValueError("E-postadressen tillhör en administratör och kan inte blockeras.")
    now = int(time.time())
    days = max(0, min(3650, int(days or 0)))
    exp = now + days * 86400 if days else None
    conn = db.connect()
    conn.execute("""INSERT INTO blocklist (kind, value, reason, created_at, created_by, created_by_name, expires_at, hits)
                    VALUES (?,?,?,?,?,?,?,0)
                    ON CONFLICT(value) DO UPDATE SET kind=excluded.kind, reason=excluded.reason,
                    created_at=excluded.created_at, created_by=excluded.created_by,
                    created_by_name=excluded.created_by_name, expires_at=excluded.expires_at""",
                 (kind, val, (str(reason or "").strip()[:200] or None), now, admin["id"], admin["username"], exp))
    conn.commit()
    invalidate()
    return kind, val


def remove(bid):
    flush()
    conn = db.connect()
    n = conn.execute("DELETE FROM blocklist WHERE id=?", (int(bid),)).rowcount
    conn.commit()
    invalidate()
    return n


def cleanup():
    """Tar bort blockeringar som gått ut för mer än 30 dagar sedan."""
    conn = db.connect()
    conn.execute("DELETE FROM blocklist WHERE expires_at IS NOT NULL AND expires_at < ?", (int(time.time()) - 30 * 86400,))
    conn.commit()
    invalidate()


def list_all():
    flush()
    now = time.time()
    out = []
    for r in db.connect().execute("SELECT * FROM blocklist ORDER BY created_at DESC"):
        d = dict(r)
        d["active"] = _alive(d["expires_at"])
        out.append(d)
    return out

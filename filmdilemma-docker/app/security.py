"""Inloggningsskydd: spärr per konto, inloggningslogg och lösenordsregler."""
import ipaddress
import re
import time

from . import config, db

MAX_FAILS = 5                 # felaktiga försök innan kontot spärras
BASE_LOCK = 15 * 60           # första spärren: 15 min, sedan dubbelt så lång varje gång (högst 24 h)
MAX_LOCK = 24 * 60 * 60
FORGET_AFTER = 24 * 60 * 60   # ett dygn utan fel: börja om från noll
KEEP_EVENTS_DAYS = 90


# ---------- Spärr per konto ----------
# Nyckeln är e-postadressen som skrevs in, oavsett om kontot finns. Då beter sig spärren likadant för
# påhittade adresser och avslöjar inte vilka konton som finns.

def _key(ident):
    return (ident or "").strip().lower()[:200]


def lock_status(ident):
    """Sekunder kvar av spärren (0 = inte spärrad)."""
    row = db.connect().execute("SELECT locked_until FROM login_failures WHERE key=?", (_key(ident),)).fetchone()
    left = (row["locked_until"] or 0) - int(time.time()) if row else 0
    return max(0, left)


def register_failure(ident):
    """Räknar ett felaktigt försök. Returnerar spärrtid i sekunder om kontot just spärrades, annars 0."""
    key, now = _key(ident), int(time.time())
    if not key:
        return 0
    conn = db.connect()
    row = conn.execute("SELECT * FROM login_failures WHERE key=?", (key,)).fetchone()
    count, level = (row["count"], row["level"]) if row else (0, 0)
    if row and (row["last_at"] or 0) < now - FORGET_AFTER:
        count, level = 0, 0
    count += 1
    locked_until, lock = (row["locked_until"] if row else 0) or 0, 0
    if count >= MAX_FAILS:
        level += 1
        lock = min(MAX_LOCK, BASE_LOCK * 2 ** (level - 1))
        locked_until, count = now + lock, 0
    conn.execute("""INSERT INTO login_failures (key, count, level, locked_until, last_at) VALUES (?,?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET count=excluded.count, level=excluded.level,
                    locked_until=excluded.locked_until, last_at=excluded.last_at""",
                 (key, count, level, locked_until, now))
    conn.commit()
    return lock


def clear_failures(ident):
    conn = db.connect()
    conn.execute("DELETE FROM login_failures WHERE key=?", (_key(ident),))
    conn.commit()


def locked_accounts():
    now = int(time.time())
    return {r["key"]: r["locked_until"] for r in db.connect().execute(
        "SELECT key, locked_until FROM login_failures WHERE locked_until > ?", (now,))}


def fmt_wait(seconds):
    m = max(1, round(seconds / 60))
    if m < 60:
        return f"{m} minut" + ("er" if m != 1 else "")
    h = round(m / 60)
    return f"{h} timm" + ("ar" if h != 1 else "e")


# ---------- Inloggningslogg ----------

def log_event(request, method, ok, user_id=None, ident=None, reason=None):
    ip = request.client.host if request is not None and request.client else None
    ua = (request.headers.get("user-agent") or "")[:300] if request is not None else None
    conn = db.connect()
    if ok and user_id and ip:
        # Ny IP-adress för ett konto som loggat in förut (inom loggens 90 dagar) → varning till admin
        if not is_home_ip(ip) and new_network(conn, user_id, ip):
            add_alert("new_ip", user_id=user_id, ident=ident, ip=ip, device=device(ua),
                      detail="via Plex" if method == "plex" else "med e-post och lösenord")
    conn.execute("INSERT INTO login_events (at, user_id, ident, method, ok, reason, ip, user_agent) VALUES (?,?,?,?,?,?,?,?)",
                 (int(time.time()), user_id, (ident or "")[:200] or None, method, 1 if ok else 0, reason, ip, ua))
    conn.execute("DELETE FROM login_events WHERE at < ?", (int(time.time()) - KEEP_EVENTS_DAYS * 86400,))
    conn.commit()


# ---------- Varningar till admin (banners) ----------

_PRIVATE = "192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,100.64.0.0/10,127.0.0.0/8,::1/128,fc00::/7"
_home_nets = None


def is_home_ip(ip):
    """Hemifrån = ADMIN_NETWORKS (hemnät och VPN). Med ADMIN_NETWORKS=any räknas privata nät som hemma."""
    global _home_nets
    if _home_nets is None:
        raw = config.ADMIN_NETWORKS.strip().lower()
        if raw in ("any", "*", "all"):
            raw = _PRIVATE
        _home_nets = []
        for part in raw.split(","):
            try:
                _home_nets.append(ipaddress.ip_network(part.strip(), strict=False))
            except ValueError:
                pass
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in _home_nets)


def _net(ip):
    """Nätet en adress hör till: IPv4 /16, IPv6 /48 (mobiloperatörer byter adress inom sådana block)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    return ipaddress.ip_network(f"{a}/{16 if a.version == 4 else 48}", strict=False)


def new_network(conn, user_id, ip):
    """Sant om kontot loggat in förut (utifrån) men aldrig från det här nätet. Första inloggningen utifrån räknas också."""
    net = _net(ip)
    if net is None:
        return False
    for r in conn.execute("SELECT DISTINCT ip FROM login_events WHERE user_id=? AND ok=1 AND ip IS NOT NULL", (user_id,)):
        try:
            if ipaddress.ip_address(r["ip"]) in net:
                return False
        except ValueError:
            continue
    return True

def add_alert(kind, user_id=None, ident=None, ip=None, device=None, detail=None, request=None, dedupe=0):
    """Sparar en varning. dedupe = sekunder: hoppa över om samma sorts varning för samma konto redan finns så nyligen."""
    conn = db.connect()
    now = int(time.time())
    if request is not None and ip is None:
        ip = request.client.host if request.client else None
        device = device or globals()["device"](request.headers.get("user-agent"))
    if dedupe and conn.execute("SELECT 1 FROM admin_alerts WHERE kind=? AND COALESCE(user_id,0)=? AND COALESCE(ident,'')=? AND at>?",
                               (kind, user_id or 0, ident or "", now - dedupe)).fetchone():
        return
    name = None
    if user_id:
        r = conn.execute("SELECT username FROM users WHERE id=?", (user_id,)).fetchone()
        name = r["username"] if r else None
    conn.execute("INSERT INTO admin_alerts (at, kind, user_id, username, ident, ip, device, detail) VALUES (?,?,?,?,?,?,?,?)",
                 (now, kind, user_id, name, (ident or "")[:200] or None, ip, device, detail))
    # Push-notis till admins enheter
    who = name or ident or "Okänt konto"
    frm = (f" från {ip}" if ip else "") + (f" ({device})" if device else "")
    title, text = {
        "new_ip": ("Inloggning från nytt nät", f"{who} loggade in utifrån{frm}" + (f" {detail}" if detail else "") + "."),
        "locked": ("Konto spärrat", f"{who} {detail or 'spärrades efter för många felaktiga lösenord'}{frm}."),
        "blocked_attempt": ("Blockerat konto", f"{who} är blockerad men försökte logga in{frm}."),
    }.get(kind, ("Varning", who + frm))
    from . import webpush
    webpush.notify_admins_bg("Filmkväll: " + title, text, "/anvandare#varningar", f"fk-{kind}-{user_id or ident or ''}")
    conn.execute("DELETE FROM admin_alerts WHERE at < ?", (now - KEEP_EVENTS_DAYS * 86400,))
    conn.commit()


def alerts(include_dismissed=False, limit=50):
    conn = db.connect()
    sql = ("SELECT a.*, u.blocked AS user_blocked, u.email AS user_email, u.auth AS user_auth FROM admin_alerts a "
           "LEFT JOIN users u ON u.id=a.user_id" + ("" if include_dismissed else " WHERE a.dismissed_at IS NULL") +
           " ORDER BY a.at DESC LIMIT ?")
    locks = locked_accounts()
    out = []
    for r in conn.execute(sql, (int(limit),)):
        d = dict(r)
        key = (d.get("user_email") or d.get("ident") or "").lower()
        d["user_locked_until"] = locks.get(key)
        d["user_blocked"] = bool(d.get("user_blocked"))
        from . import blocklist
        d["ip_protected"] = blocklist.is_protected(d["ip"]) if d.get("ip") else True
        d["ip_blocked"] = bool(blocklist.check_ip(d.get("ip")))
        em = d.get("user_email") or (d.get("ident") if "@" in (d.get("ident") or "") else None)
        d["email"] = em
        d["email_blocked"] = bool(blocklist.check_email(em)) if em else False
        out.append(d)
    return out


def events(limit=100, user_id=None, failed_only=False):
    where, args = [], []
    if user_id:
        where.append("e.user_id=?")
        args.append(user_id)
    if failed_only:
        where.append("e.ok=0")
    sql = ("SELECT e.*, u.username FROM login_events e LEFT JOIN users u ON u.id=e.user_id"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY e.at DESC LIMIT ?")
    return [dict(r) for r in db.connect().execute(sql, (*args, int(limit)))]


def device(ua):
    """Kort beskrivning av webbläsare och system ur User-Agent."""
    ua = ua or ""
    browser = next((n for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                   ("CriOS", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), None)
    system = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                  ("Windows", "Windows"), ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"),
                                  ("Linux", "Linux")) if k in ua), None)
    if browser and system:
        return f"{browser} på {system}"
    return browser or system or "Okänd enhet"


# ---------- Lösenordsregler ----------

MIN_PASSWORD = 12

# De vanligaste lösenorden i läckor (plus svenska varianter). Jämförs utan siffror och tecken i slutet.
COMMON = set("""
password passw0rd lösenord losenord losen qwerty qwertyuiop qwertz azerty asdfgh asdfghjkl zxcvbnm
abc abcdef abcdefg abcd letmein welcome välkommen valkommen admin administrator root user guest test
login master monkey dragon football baseball soccer hockey fotboll innebandy sunshine shadow superman
batman iloveyou trustno1 princess starwars whatever freedom secret hemligt hemlig sommar vinter hosten
varen hösten våren solsken kärlek karlek hejsan hejhej sverige stockholm goteborg göteborg malmö malmo
filmkväll filmkvall filmforslag filmförslag plex plexserver unraid pfsense netflix movie movies film
filmer serier qazwsx zaq1 1q2w3e 1qaz2wsx changeme default access hello hallå hallo blomma katten hunden
""".split())


def password_problem(pw, name=None, email=None):
    """Förklaring om lösenordet är för svagt, annars None."""
    pw = pw or ""
    if len(pw) < MIN_PASSWORD:
        return f"Lösenordet måste vara minst {MIN_PASSWORD} tecken."
    if len(pw) > 200:
        return "Lösenordet är för långt."
    low = pw.lower()
    if len(set(low)) <= 3:
        return "Lösenordet är för enkelt – använd fler olika tecken."
    seq = "abcdefghijklmnopqrstuvwxyzåäö0123456789"
    if low in seq or low in seq[::-1] or low.isdigit() and low in "01234567890123456789" * 2:
        return "Lösenordet är för enkelt – undvik följder som abcd eller 1234."
    core = re.sub(r"^[^a-zåäö]+|[^a-zåäö]+$", "", low)          # utan siffror/tecken före och efter
    letters = re.sub(r"[^a-zåäö]", "", low)                      # bara bokstäverna
    if core in COMMON or low in COMMON or re.sub(r"\d+", "", low) in COMMON or letters in COMMON or \
            any(len(w) >= 5 and letters.startswith(w) and len(letters) - len(w) <= 3 for w in COMMON):
        return "Lösenordet är för vanligt och finns i listor över läckta lösenord. Välj något annat."
    for part in [(email or "").split("@")[0].lower(), *(name or "").lower().split()]:
        if len(part) >= 4 and part in low:
            return "Lösenordet får inte innehålla ditt namn eller din e-postadress."
    return None

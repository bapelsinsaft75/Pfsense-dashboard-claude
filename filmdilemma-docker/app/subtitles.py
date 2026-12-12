"""Egna undertexter: SRT eller WebVTT som användaren laddar upp, sparas som WebVTT."""
import re

MAX_BYTES = 2 * 1024 * 1024
MAX_PER_TITLE = 10

_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_ARROW = re.compile(r"^\s*(\S+)\s*-->\s*(\S+)(.*)$")
_TAG = re.compile(r"</?(?!(?:b|i|u)\b)[a-zA-Z][^>]*>|\{\\[^}]*\}")   # tar bort font-taggar och {\an8} m.m.


class SubtitleError(ValueError):
    pass


def _ms(t):
    m = _TIME.fullmatch(t.strip())
    if not m:
        raise SubtitleError
    h, mi, s, frac = m.groups()
    return ((int(h or 0) * 60 + int(mi)) * 60 + int(s)) * 1000 + int(frac.ljust(3, "0"))


def _fmt(ms):
    ms = max(0, int(ms))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def decode(raw):
    """Undertextfiler är ofta UTF-8, men äldre svenska filer är Windows-1252/Latin-1."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def to_vtt(text):
    """Läser SRT eller WebVTT och returnerar ren WebVTT. Kastar SubtitleError om inget hittas."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    cues = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln for ln in block.split("\n")]
        while lines and not lines[0].strip():
            lines.pop(0)
        idx = next((i for i, ln in enumerate(lines[:3]) if "-->" in ln), None)
        if idx is None:
            continue
        m = _ARROW.match(lines[idx])
        if not m:
            continue
        try:
            start, end = _ms(m.group(1)), _ms(m.group(2))
        except SubtitleError:
            continue
        body = "\n".join(_TAG.sub("", ln).strip() for ln in lines[idx + 1:]).strip()
        body = body.replace("-->", "→")
        if body and end > start:
            cues.append((start, end, body))
    if not cues:
        raise SubtitleError("Hittade inga undertexter i filen. Använd en .srt- eller .vtt-fil.")
    cues.sort(key=lambda c: c[0])
    out = ["WEBVTT", ""]
    for start, end, body in cues:
        out += [f"{_fmt(start)} --> {_fmt(end)}", body, ""]
    return "\n".join(out)

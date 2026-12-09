"""Feedback from the site's "Feedback" button: words, screenshots, a voice note, and what page it came from.

Everything lands in the India database (the US pages post to the India app too), with the files in
DATA_DIR/feedback/<id>/. A voice note is written out as text by a cheap Gemini model (Hindi or English),
then Parth gets a short WhatsApp in his own chat through Hermes (/run/hermes-notify.sock: Hermes picks
the recipient, never this app). Review and tick off at /feedback; `stock-council feedback` lists open ones.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import socket
import subprocess
import threading
from datetime import datetime, timezone

from .config import DATA_DIR
from .store import connect, ensure_schema

log = logging.getLogger(__name__)
DIR = DATA_DIR / "feedback"
NOTIFY_SOCKET = os.environ.get("SC_NOTIFY_SOCKET", "/run/hermes-notify.sock")
SITE = os.environ.get("SC_SITE_URL", "https://screen.parthchandak.info")
VOICE_MODEL = "google/gemini-3.8-flash"
MAX_IMAGES = 6
MAX_IMAGE_BYTES = 8_000_000
MAX_VOICE_BYTES = 20_000_000
IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic", "image/heif": "heic",
               "image/gif": "gif"}
VOICE_TYPES = {"audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac", "audio/webm": "webm",
               "audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/wav": "wav"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, who TEXT, text TEXT,
    page TEXT, title TEXT, market TEXT, context TEXT,       -- context: screen size, device, build, recent errors
    files TEXT NOT NULL DEFAULT '[]',                       -- [{"name": "shot-1.jpg", "kind": "screen|photo|voice"}]
    transcript TEXT, status TEXT NOT NULL DEFAULT 'new',    -- new | done
    done_at TEXT, notified TEXT
);
"""


def db():
    conn = connect()
    ensure_schema(conn, "feedback", SCHEMA)
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def row(r) -> dict:
    d = dict(r)
    d["files"] = json.loads(d.get("files") or "[]")
    d["context"] = json.loads(d.get("context") or "{}")
    d["path"] = re.sub(r"^https?://[^/]+", "", d.get("page") or "") or "/"
    return d


def save(*, text: str, who: str, page: str, title: str, market: str, context: dict,
         images: list[tuple[str, str, bytes]], voice: tuple[str, bytes] | None) -> int:
    """images: (kind, content_type, bytes) with kind 'screen' or 'photo'; voice: (content_type, bytes)."""
    text = (text or "").strip()[:8000]
    if not text and not images and not voice:
        raise ValueError("Write something, add a picture or record a voice note first.")
    conn = db()
    cur = conn.execute("INSERT INTO feedback (created, who, text, page, title, market, context) VALUES (?,?,?,?,?,?,?)",
                       (_now(), (who or "")[:40] or None, text, (page or "")[:500], (title or "")[:200],
                        market if market in ("in", "us") else None, json.dumps(context or {})[:20000]))
    fid = cur.lastrowid
    conn.commit()
    folder = DIR / str(fid)
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for i, (kind, ctype, data) in enumerate(images[:MAX_IMAGES], 1):
        ext = IMAGE_TYPES.get(ctype.split(";")[0].strip().lower())
        if not ext or len(data) > MAX_IMAGE_BYTES or not data:
            continue
        name = f"{'screen' if kind == 'screen' else 'photo'}-{i}.{ext}"
        (folder / name).write_bytes(data)
        files.append({"name": name, "kind": "screen" if kind == "screen" else "photo"})
    if voice and voice[1] and len(voice[1]) <= MAX_VOICE_BYTES:
        ext = VOICE_TYPES.get(voice[0].split(";")[0].strip().lower(), "m4a")
        name = f"voice.{ext}"
        (folder / name).write_bytes(voice[1])
        files.append({"name": name, "kind": "voice"})
    conn.execute("UPDATE feedback SET files=? WHERE id=?", (json.dumps(files), fid))
    conn.commit()
    threading.Thread(target=_after_save, args=(fid,), daemon=True).start()
    return fid


def _after_save(fid: int) -> None:
    """Off the request: write out the voice note, then tell Parth. Neither may lose the feedback itself."""
    try:
        transcribe(fid)
    except Exception as e:
        log.warning("feedback %s: voice note not written out: %s", fid, e)
    try:
        notify(fid)
    except Exception as e:
        log.warning("feedback %s: WhatsApp not sent: %s", fid, e)


def transcribe(fid: int) -> str | None:
    conn = db()
    f = row(conn.execute("SELECT * FROM feedback WHERE id=?", (fid,)).fetchone())
    voice = next((x for x in f["files"] if x["kind"] == "voice"), None)
    if not voice:
        return None
    src = DIR / str(fid) / voice["name"]
    mp3 = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000",
                          "-b:a", "32k", "-f", "mp3", "-"], capture_output=True, timeout=120, check=True).stdout
    from .council import _chat
    prompt = ("This is a voice note giving feedback on a stock-screening website. Write down exactly what is said, "
              "in the language spoken (Hindi in Devanagari, English as English, mixed as spoken). "
              "Reply with the words only, no notes. If nothing is said, reply with: (no speech)")
    data = _chat(VOICE_MODEL, [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "input_audio", "input_audio": {"data": base64.b64encode(mp3).decode(), "format": "mp3"}}]}],
        max_tokens=4000, timeout=120, purpose="feedback-voice", effort="low")
    text = (data["choices"][0]["message"].get("content") or "").strip()
    conn.execute("UPDATE feedback SET transcript=? WHERE id=?", (text[:8000], fid))
    conn.commit()
    return text


def message(f: dict) -> tuple[str, str]:
    """(title, body) for WhatsApp: who, which page, the words, what is attached, and the link."""
    who = f.get("who") or "Someone"
    title = f"Sabha feedback #{f['id']} from {who}"
    page = re.sub(r"^https?://[^/]+", "", f.get("page") or "") or "/"
    pics = sum(1 for x in f["files"] if x["kind"] != "voice")
    has_voice = any(x["kind"] == "voice" for x in f["files"])
    lines = [f"Page: {(f.get('title') or '').replace(' · Sabha', '')} ({page})"]
    if f.get("text"):
        lines += ["", f["text"][:1500]]
    if f.get("transcript"):
        lines += ["", "Voice: " + f["transcript"][:1500]]
    elif has_voice:
        lines += ["", "Voice note attached (not written out)."]
    extras = [f"{pics} picture{'s' if pics != 1 else ''}"] if pics else []
    lines += ["", " · ".join(extras + [f"{SITE}/feedback#f{f['id']}"])]
    return title, "\n".join(lines)


def notify(fid: int) -> None:
    conn = db()
    f = row(conn.execute("SELECT * FROM feedback WHERE id=?", (fid,)).fetchone())
    title, body = message(f)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(30)
        s.connect(NOTIFY_SOCKET)
        s.sendall((title + "\n" + body).encode("utf-8")[:3900])
        s.shutdown(socket.SHUT_WR)
        reply = s.recv(200).decode("utf-8", "replace").strip()
    if reply != "ok":
        raise RuntimeError(reply or "no reply")
    conn.execute("UPDATE feedback SET notified=? WHERE id=?", (_now(), fid))
    conn.commit()


def listing(status: str | None = None, limit: int = 200) -> list[dict]:
    q = "SELECT * FROM feedback" + (" WHERE status=?" if status else "") + " ORDER BY id DESC LIMIT ?"
    return [row(r) for r in db().execute(q, ((status, limit) if status else (limit,)))]


def count_new() -> int:
    try:
        return db().execute("SELECT count(*) FROM feedback WHERE status='new'").fetchone()[0]
    except Exception:
        return 0


def set_status(fid: int, status: str) -> None:
    if status not in ("new", "done"):
        raise ValueError(status)
    conn = db()
    conn.execute("UPDATE feedback SET status=?, done_at=? WHERE id=?", (status, _now() if status == "done" else None, fid))
    conn.commit()


def file_path(fid: int, name: str):
    """The stored file, only if it belongs to that feedback (no paths from the URL reach the disk)."""
    r = db().execute("SELECT files FROM feedback WHERE id=?", (fid,)).fetchone()
    if not r or name not in {x["name"] for x in json.loads(r["files"] or "[]")}:
        return None
    p = DIR / str(fid) / name
    return p if p.is_file() else None

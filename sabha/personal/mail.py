"""Email for the personal agent: read the owner's inbox over IMAP, send over SMTP.

The SMTP account is the one Notifications already use (notify.json email: host, port, user, password); for Gmail an
app password works for both IMAP and SMTP. The IMAP host is personal.json mail.imap_host, else derived from the SMTP
host (smtp.gmail.com -> imap.gmail.com). Reading uses BODY.PEEK, so a message the agent reads stays unread for the owner.
Standard library only.
"""

from __future__ import annotations

import email
import html
import imaplib
import re
import smtplib
import ssl
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr, parsedate_to_datetime

TIMEOUT = 30
TEXT_CHARS = 8000


def imap_host(smtp: dict, mail: dict) -> str:
    if mail.get("imap_host"):
        return mail["imap_host"]
    h = str(smtp.get("host") or "")
    return ("imap." + h[5:]) if h.startswith("smtp.") else h


def ready(smtp: dict) -> bool:
    return bool(smtp.get("host") and smtp.get("user") and smtp.get("password"))


def _dec(s) -> str:
    try:
        return str(make_header(decode_header(s or "")))
    except Exception:  # noqa: BLE001 (a broken header is shown as it is)
        return str(s or "")


def _connect(smtp: dict, mail: dict) -> imaplib.IMAP4_SSL:
    m = imaplib.IMAP4_SSL(imap_host(smtp, mail), int(mail.get("imap_port") or 993), timeout=TIMEOUT)
    m.login(smtp["user"], smtp["password"])
    return m


def _text_of(msg) -> tuple[str, list[str]]:
    plain, htm, files = [], [], []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name or (part.get("Content-Disposition") or "").lower().startswith("attachment"):
            files.append(_dec(name) or "(attachment)")
            continue
        ctype = part.get_content_type()
        try:
            body = part.get_payload(decode=True) or b""
            text = body.decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        (plain if ctype == "text/plain" else htm if ctype == "text/html" else []).append(text)
    if plain:
        return "\n".join(plain).strip(), files
    raw = "\n".join(htm)
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", raw)
    return re.sub(r"[ \t]+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip(), files


def _head(msg, uid: str, flags: str) -> dict:
    try:
        when = parsedate_to_datetime(msg.get("Date")).isoformat(timespec="minutes")
    except Exception:  # noqa: BLE001
        when = str(msg.get("Date") or "")
    return {"id": uid, "from": _dec(msg.get("From")), "to": _dec(msg.get("To")), "subject": _dec(msg.get("Subject")) or "(no subject)",
            "date": when, "unread": "\\Seen" not in flags}


def inbox(smtp: dict, mail: dict, query: str = "", unread_only: bool = False, limit: int = 10, folder: str = "INBOX") -> list[dict]:
    """The newest messages first. query: words to look for (Gmail search syntax works on Gmail: from:x newer_than:2d)."""
    m = _connect(smtp, mail)
    try:
        m.select(folder, readonly=True)
        gmail = "gmail" in imap_host(smtp, mail)
        q = query.replace('"', " ").strip()
        if q and gmail:
            crit = ["X-GM-RAW", f'"{q}"'] + (["UNSEEN"] if unread_only else [])
        elif q:
            crit = ["TEXT", f'"{q}"'] + (["UNSEEN"] if unread_only else [])
        else:
            crit = ["UNSEEN"] if unread_only else ["ALL"]
        typ, data = m.uid("search", None, *crit)
        uids = (data[0] or b"").split()[-max(1, min(int(limit), 50)):][::-1]
        out = []
        for uid in uids:
            typ, d = m.uid("fetch", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])")
            for item in d or []:
                if isinstance(item, tuple):
                    flags = item[0].decode("latin-1", "replace")
                    out.append(_head(email.message_from_bytes(item[1]), uid.decode(), flags))
        return out
    finally:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass


def read(smtp: dict, mail: dict, uid: str, folder: str = "INBOX") -> dict:
    m = _connect(smtp, mail)
    try:
        m.select(folder, readonly=True)
        typ, d = m.uid("fetch", str(uid).encode(), "(FLAGS BODY.PEEK[])")
        for item in d or []:
            if isinstance(item, tuple):
                msg = email.message_from_bytes(item[1])
                text, files = _text_of(msg)
                rec = _head(msg, str(uid), item[0].decode("latin-1", "replace"))
                rec.update(text=text[:TEXT_CHARS], cut=len(text) > TEXT_CHARS, attachments=files,
                           message_id=msg.get("Message-ID") or "", reply_to=_dec(msg.get("Reply-To")) or rec["from"])
                return rec
        raise LookupError(f"no message with id {uid} in {folder}")
    finally:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass


def send(smtp: dict, to: list[str], subject: str, body: str, cc: list[str] | None = None, in_reply_to: str = "",
         attachments: list[tuple[str, bytes, str]] | None = None, calendar: str = "") -> str:
    """Send one message from the owner's account. calendar: an iCalendar METHOD:REQUEST text (an invitation)."""
    msg = EmailMessage()
    msg["From"] = smtp["user"]
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject[:250]
    msg["Message-ID"] = make_msgid(domain=(parseaddr(smtp["user"])[1].split("@")[-1] or None))
    if in_reply_to:
        msg["In-Reply-To"] = msg["References"] = in_reply_to
    msg.set_content(body)
    if calendar:
        msg.add_alternative(calendar, subtype="calendar", params={"method": "REQUEST"})
        msg.add_attachment(calendar.encode(), maintype="application", subtype="ics", filename="invite.ics")
    for name, data, mime in attachments or []:
        main, _, sub = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=name)
    port = int(smtp.get("port") or 465)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(smtp["host"], port, timeout=TIMEOUT, context=ctx) as s:
            s.login(smtp["user"], smtp["password"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(smtp["host"], port, timeout=TIMEOUT) as s:
            s.starttls(context=ctx)
            s.login(smtp["user"], smtp["password"])
            s.send_message(msg)
    return msg["Message-ID"]

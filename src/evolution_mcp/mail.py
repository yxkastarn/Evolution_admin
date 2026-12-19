"""Message parsing and draft construction."""

from __future__ import annotations

import email
import email.policy
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage, Message
from email.utils import formataddr, getaddresses, make_msgid, parsedate_to_datetime, formatdate

_WS = re.compile(r"[ \t\r\f\v]+")
_TAGS = re.compile(r"<[^>]+>")
_STYLE = re.compile(r"<(style|script)[^>]*>.*?</\1>", re.S | re.I)


@dataclass
class MessageSummary:
    uid: str
    mailbox: str
    subject: str = ""
    from_: str = ""
    from_address: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    date: datetime | None = None
    message_id: str | None = None
    flags: set[str] = field(default_factory=set)
    size: int | None = None
    snippet: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def unread(self) -> bool:
        return "\\Seen" not in self.flags

    @property
    def flagged(self) -> bool:
        return "\\Flagged" in self.flags

    @property
    def is_mailing_list(self) -> bool:
        h = self.headers
        prec = h.get("precedence", "").lower()
        return bool(h.get("list-id") or h.get("list-unsubscribe") or prec in ("bulk", "list", "junk"))

    @property
    def is_automated(self) -> bool:
        auto = self.headers.get("auto-submitted", "").lower()
        local = self.from_address.split("@", 1)[0].lower()
        return (auto not in ("", "no")) or any(
            token in local for token in ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon")
        )

    def as_dict(self) -> dict:
        from .config import keyword_label

        labels = [keyword_label(f) for f in sorted(self.flags) if not f.startswith("\\")]
        return {
            "uid": self.uid,
            "mailbox": self.mailbox,
            "subject": self.subject,
            "from": self.from_,
            "to": self.to,
            "cc": self.cc,
            "date": self.date.isoformat() if self.date else None,
            "unread": self.unread,
            "flagged": self.flagged,
            "labels": labels,
            "mailing_list": self.is_mailing_list,
            "snippet": self.snippet,
        }


def parse_bytes(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=email.policy.default)  # type: ignore[return-value]


def _decode_header(msg: Message, name: str) -> str:
    try:
        value = msg.get(name)
    except Exception:  # malformed header
        return ""
    return str(value).strip() if value is not None else ""


def _addresses(msg: Message, name: str) -> list[str]:
    values = []
    try:
        values = msg.get_all(name) or []
    except Exception:
        return []
    out = []
    for display, addr in getaddresses([str(v) for v in values]):
        if addr:
            out.append(formataddr((display, addr)) if display else addr)
    return out


def html_to_text(markup: str) -> str:
    markup = _STYLE.sub(" ", markup)
    markup = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", markup, flags=re.I)
    return html.unescape(_TAGS.sub(" ", markup))


def body_text(msg: Message) -> str:
    """Best-effort plain text of a message (prefers text/plain over text/html)."""
    plain: list[str] = []
    htmls: list[str] = []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart():
            continue
        if part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            content = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if not isinstance(content, str):
            continue
        (plain if ctype == "text/plain" else htmls).append(content)
    if any(p.strip() for p in plain):
        text = "\n".join(plain)
    elif htmls:
        text = html_to_text("\n".join(htmls))
    else:
        text = ""
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    cleaned: list[str] = []
    for line in lines:
        if line or (cleaned and cleaned[-1]):
            cleaned.append(line)
    return "\n".join(cleaned).strip()


def attachments(msg: Message) -> list[dict]:
    out = []
    for part in msg.walk():
        if part.get_content_disposition() == "attachment" or (
            part.get_filename() and not part.is_multipart()
        ):
            payload = part.get_payload(decode=True) or b""
            out.append(
                {"filename": part.get_filename(), "content_type": part.get_content_type(), "size": len(payload)}
            )
    return out


SUMMARY_HEADERS = (
    "list-id", "list-unsubscribe", "precedence", "auto-submitted", "x-priority",
    "importance", "priority", "in-reply-to", "references", "reply-to",
)


def summarize(raw: bytes, *, uid: str, mailbox: str, flags: set[str], size: int | None = None,
              internal_date: datetime | None = None, snippet_chars: int = 600) -> MessageSummary:
    msg = parse_bytes(raw)
    date = None
    try:
        date_hdr = msg.get("date")
        if date_hdr:
            date = parsedate_to_datetime(str(date_hdr))
    except Exception:
        date = None
    if date is None:
        date = internal_date
    if date is not None and date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)

    from_list = _addresses(msg, "from")
    from_addr = ""
    if from_list:
        from_addr = getaddresses([from_list[0]])[0][1].lower()

    text = ""
    try:
        text = body_text(msg)
    except Exception:
        text = ""
    snippet = re.sub(r"\s+", " ", text)[:snippet_chars]

    headers = {h: _decode_header(msg, h) for h in SUMMARY_HEADERS if msg.get(h) is not None}
    return MessageSummary(
        uid=uid,
        mailbox=mailbox,
        subject=_decode_header(msg, "subject"),
        from_=from_list[0] if from_list else "",
        from_address=from_addr,
        to=_addresses(msg, "to"),
        cc=_addresses(msg, "cc"),
        date=date,
        message_id=_decode_header(msg, "message-id") or None,
        flags=set(flags),
        size=size,
        snippet=snippet,
        headers=headers,
    )


def _domain(address: str | None) -> str | None:
    if address and "@" in address:
        return address.rsplit("@", 1)[1]
    return None


def _reply_subject(subject: str) -> str:
    if re.match(r"^\s*(re|sv|aw|vs)\s*:", subject, re.I):
        return subject
    return f"Re: {subject}"


def build_draft(
    *,
    from_address: str | None,
    from_name: str | None,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    identity_uid: str | None = None,
    reply_to_message: EmailMessage | None = None,
    reply_all: bool = False,
    quote_original: bool = True,
) -> EmailMessage:
    """Build an RFC 5322 draft. When replying, threading headers and quoting are added."""
    msg = EmailMessage()
    if from_address:
        msg["From"] = formataddr((from_name, from_address)) if from_name else from_address
    to = list(to or [])
    cc = list(cc or [])

    if reply_to_message is not None:
        orig = reply_to_message
        if not to:
            to = _addresses(orig, "reply-to") or _addresses(orig, "from")
        if reply_all:
            me = (from_address or "").lower()
            seen = {getaddresses([a])[0][1].lower() for a in to + cc}
            for addr in _addresses(orig, "to") + _addresses(orig, "cc"):
                bare = getaddresses([addr])[0][1].lower()
                if bare and bare != me and bare not in seen:
                    cc.append(addr)
                    seen.add(bare)
        orig_subject = _decode_header(orig, "subject")
        subject = subject or _reply_subject(orig_subject)
        orig_id = _decode_header(orig, "message-id")
        if orig_id:
            msg["In-Reply-To"] = orig_id
            refs = _decode_header(orig, "references")
            msg["References"] = f"{refs} {orig_id}".strip()
        if quote_original:
            orig_from = _addresses(orig, "from")
            orig_date = _decode_header(orig, "date")
            quoted = "\n".join("> " + line if line else ">" for line in body_text(orig).splitlines())
            header_line = f"On {orig_date}, {orig_from[0] if orig_from else 'the sender'} wrote:"
            body = f"{body.rstrip()}\n\n{header_line}\n{quoted}\n"

    if to:
        msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=_domain(from_address))
    if identity_uid:
        # Lets Evolution's composer pick the right identity when the draft is opened.
        msg["X-Evolution-Identity"] = identity_uid
    msg.set_content(body)
    return msg

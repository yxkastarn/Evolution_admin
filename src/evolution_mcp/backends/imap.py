"""IMAP backend.

Works against the same server Evolution uses, so every change (moves, flags,
labels, drafts) shows up in Evolution after its next folder refresh.
Evolution labels are IMAP keywords such as ``$Labelimportant``.
"""

from __future__ import annotations

import imaplib
import re
import ssl
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .. import imap_utf7
from ..mail import MessageSummary, summarize
from .base import BackendError, MailBackend

_LIST_RE = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+)$')
_UID_RE = re.compile(rb"\bUID (\d+)")
_FLAGS_RE = re.compile(rb"\bFLAGS \(([^)]*)\)")
_SIZE_RE = re.compile(rb"\bRFC822\.SIZE (\d+)")
_IDATE_RE = re.compile(rb'\bINTERNALDATE "([^"]+)"')
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def quote_mailbox(name: str) -> str:
    encoded = imap_utf7.encode(name)
    return '"' + encoded.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _unquote(value: bytes) -> str:
    text = value.decode("utf-8", errors="replace").strip()
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return imap_utf7.decode(text)


def parse_list_response(lines: list) -> list[tuple[str, set[str]]]:
    out = []
    pending_literal = None
    for item in lines:
        if item is None:
            continue
        if isinstance(item, tuple):  # literal mailbox name
            head, literal = item
            m = re.match(rb"^\(([^)]*)\)", head)
            out.append((imap_utf7.decode(literal.decode("utf-8", errors="replace")),
                        set(m.group(1).decode().split()) if m else set()))
            pending_literal = True
            continue
        if pending_literal and item in (b"", b")"):
            pending_literal = None
            continue
        m = _LIST_RE.match(item)
        if not m:
            continue
        out.append((_unquote(m.group("name")), set(m.group("flags").decode().split())))
    return out


def parse_fetch_response(data: list) -> list[dict]:
    """Group imaplib FETCH output into records with uid/flags/size/date/body."""
    records: list[dict] = []
    current: dict | None = None
    for item in data:
        if item is None:
            continue
        if isinstance(item, tuple):
            meta, literal = item
            if current is not None and _UID_RE.search(meta) is None and not re.match(rb"^\d+ \(", meta):
                # continuation literal of same message (unusual)
                current["meta"] += meta
                current["body"] = current.get("body") or literal
                continue
            current = {"meta": meta, "body": literal}
            records.append(current)
        elif isinstance(item, bytes):
            if current is not None and not re.match(rb"^\d+ \(", item):
                current["meta"] += item
            else:
                current = {"meta": item, "body": None}
                records.append(current)
    out = []
    for rec in records:
        meta = rec["meta"]
        uid = _UID_RE.search(meta)
        if not uid:
            continue
        flags = _FLAGS_RE.search(meta)
        size = _SIZE_RE.search(meta)
        idate = _IDATE_RE.search(meta)
        out.append({
            "uid": uid.group(1).decode(),
            "flags": set(flags.group(1).decode(errors="replace").split()) if flags else set(),
            "size": int(size.group(1)) if size else None,
            "internal_date": _parse_internaldate(idate.group(1).decode()) if idate else None,
            "body": rec["body"],
        })
    return out


def _parse_internaldate(value: str) -> datetime | None:
    try:
        return datetime.strptime(value.strip(), "%d-%b-%Y %H:%M:%S %z")
    except ValueError:
        try:
            return parsedate_to_datetime(value)
        except Exception:
            return None


def _imap_date(dt: datetime) -> str:
    return f"{dt.day:02d}-{_MONTHS[dt.month - 1]}-{dt.year}"


def _uid_set(uids: list[str]) -> str:
    clean = []
    for u in uids:
        u = str(u).strip()
        if not u.isdigit():
            raise BackendError(f"Invalid IMAP UID: {u!r}")
        clean.append(u)
    if not clean:
        raise BackendError("No message UIDs given")
    return ",".join(clean)


class ImapBackend(MailBackend):
    supports_keywords = True

    def __init__(self, host: str, port: int, user: str, password: str, security: str = "ssl",
                 timeout: float = 60.0, ssl_context: ssl.SSLContext | None = None):
        ctx = ssl_context or ssl.create_default_context()
        try:
            if security == "ssl":
                self.conn = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=timeout)
            else:
                self.conn = imaplib.IMAP4(host, port, timeout=timeout)
                if security == "starttls":
                    self.conn.starttls(ssl_context=ctx)
            self.conn.login(user, password)
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as exc:
            raise BackendError(f"IMAP connection to {host}:{port} failed: {exc}") from exc
        self.capabilities = {c.upper() for c in self.conn.capabilities}
        self._selected: tuple[str, bool] | None = None

    # -- helpers -------------------------------------------------------------
    def _check(self, typ, data, what: str):
        if typ != "OK":
            detail = b" ".join(d for d in data if isinstance(d, bytes)).decode(errors="replace")
            raise BackendError(f"IMAP {what} failed: {detail}")
        return data

    def _select(self, mailbox: str, readonly: bool) -> None:
        if self._selected == (mailbox, readonly):
            return
        typ, data = self.conn.select(quote_mailbox(mailbox), readonly=readonly)
        if typ != "OK":
            self._selected = None
            raise BackendError(f"Cannot open mailbox '{mailbox}': {data}")
        self._selected = (mailbox, readonly)

    def _uid(self, command: str, *args):
        try:
            typ, data = self.conn.uid(command, *args)
        except imaplib.IMAP4.error as exc:
            raise BackendError(f"IMAP UID {command} failed: {exc}") from exc
        return self._check(typ, data, f"UID {command}")

    # -- API -------------------------------------------------------------------
    def list_mailboxes(self) -> list[str]:
        typ, data = self.conn.list()
        self._check(typ, data, "LIST")
        return sorted(name for name, flags in parse_list_response(data)
                      if "\\Noselect" not in flags and "\\NonExistent" not in flags)

    def fetch_summaries(self, mailbox, *, unread_only=False, flagged_only=False, since=None,
                        limit=50, snippet_bytes=20000) -> list[MessageSummary]:
        self._select(mailbox, readonly=True)
        criteria = []
        if unread_only:
            criteria.append("UNSEEN")
        if flagged_only:
            criteria.append("FLAGGED")
        if since:
            criteria += ["SINCE", _imap_date(since)]
        data = self._uid("SEARCH", *(criteria or ["ALL"]))
        uids = [u.decode() for u in (data[0] or b"").split()]
        uids = sorted(uids, key=int, reverse=True)[: max(1, limit)]
        if not uids:
            return []
        spec = f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[]<0.{int(snippet_bytes)}>)"
        fetched = parse_fetch_response(self._uid("FETCH", ",".join(uids), spec))
        out = []
        for rec in fetched:
            out.append(summarize(rec["body"] or b"", uid=rec["uid"], mailbox=mailbox, flags=rec["flags"],
                                 size=rec["size"], internal_date=rec["internal_date"]))
        out.sort(key=lambda m: int(m.uid), reverse=True)
        return out

    def fetch_raw(self, mailbox, uid):
        self._select(mailbox, readonly=True)
        fetched = parse_fetch_response(self._uid("FETCH", _uid_set([uid]), "(UID FLAGS BODY.PEEK[])"))
        if not fetched or fetched[0]["body"] is None:
            raise BackendError(f"Message {uid} not found in {mailbox}")
        return fetched[0]["body"], fetched[0]["flags"]

    def _store(self, mailbox, uids, flags, op):
        self._select(mailbox, readonly=False)
        self._uid("STORE", _uid_set(uids), op, "(" + " ".join(flags) + ")")

    def add_flags(self, mailbox, uids, flags):
        self._store(mailbox, uids, flags, "+FLAGS.SILENT")

    def remove_flags(self, mailbox, uids, flags):
        self._store(mailbox, uids, flags, "-FLAGS.SILENT")

    def move(self, mailbox, uids, target):
        uid_set = _uid_set(uids)
        self._select(mailbox, readonly=False)
        if "MOVE" in self.capabilities:
            self._uid("MOVE", uid_set, quote_mailbox(target))
            return
        self._uid("COPY", uid_set, quote_mailbox(target))
        self._uid("STORE", uid_set, "+FLAGS.SILENT", "(\\Deleted)")
        if "UIDPLUS" in self.capabilities:
            self._uid("EXPUNGE", uid_set)
        # Without UIDPLUS the originals stay marked \Deleted; Evolution expunges them
        # on its own schedule. We never run a plain EXPUNGE, which could remove
        # other messages the user marked as deleted.

    def append_draft(self, folder, raw):
        typ, data = self.conn.append(
            quote_mailbox(folder), "(\\Draft \\Seen)",
            imaplib.Time2Internaldate(datetime.now(timezone.utc)), raw,
        )
        self._check(typ, data, f"APPEND to {folder}")

    def close(self):
        try:
            if self._selected:
                self.conn.close()
        except Exception:
            pass
        try:
            self.conn.logout()
        except Exception:
            pass

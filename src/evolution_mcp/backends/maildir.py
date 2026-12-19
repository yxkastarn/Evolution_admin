"""Maildir backend for Evolution's "On This Computer" folders.

Evolution stores local folders as Maildir++ (``~/.local/share/evolution/mail/local``):
the top directory is the Inbox and sub-folders are ``.Name`` directories with
``.`` as hierarchy separator. Evolution keeps labels in its own summary
database, not in the Maildir file names, so only the standard flags
(Seen, Flagged, Draft, ...) can be changed here; label requests are reported
back as unsupported.
"""

from __future__ import annotations

import mailbox as mb
from datetime import datetime, timezone
from pathlib import Path

from ..mail import MessageSummary, summarize
from .base import BackendError, MailBackend

_FLAG_TO_MAILDIR = {"\\Seen": "S", "\\Flagged": "F", "\\Answered": "R", "\\Draft": "D", "\\Deleted": "T"}
_MAILDIR_TO_FLAG = {v: k for k, v in _FLAG_TO_MAILDIR.items()}


class MaildirBackend(MailBackend):
    supports_keywords = False

    def __init__(self, path: Path):
        if not path.is_dir():
            raise BackendError(f"Maildir not found: {path}")
        self.root = mb.Maildir(str(path), create=False)

    def _folder(self, name: str) -> mb.Maildir:
        if name.lower() == "inbox":
            return self.root
        try:
            return self.root.get_folder(name)
        except mb.NoSuchMailboxError:
            raise BackendError(f"Folder not found: {name}") from None

    def list_mailboxes(self) -> list[str]:
        return ["Inbox"] + sorted(self.root.list_folders())

    @staticmethod
    def _flags(msg: mb.MaildirMessage) -> set[str]:
        return {_MAILDIR_TO_FLAG[c] for c in msg.get_flags() if c in _MAILDIR_TO_FLAG}

    def fetch_summaries(self, mailbox, *, unread_only=False, flagged_only=False, since=None,
                        limit=50, snippet_bytes=20000) -> list[MessageSummary]:
        folder = self._folder(mailbox)
        items = []
        for key in folder.iterkeys():
            try:
                msg = folder.get_message(key)
            except (KeyError, OSError):
                continue
            flags = self._flags(msg)
            if unread_only and "\\Seen" in flags:
                continue
            if flagged_only and "\\Flagged" not in flags:
                continue
            mdate = datetime.fromtimestamp(msg.get_date(), tz=timezone.utc)
            if since and mdate < since:
                continue
            items.append((mdate, key, msg, flags))
        items.sort(key=lambda t: t[0], reverse=True)
        out = []
        for mdate, key, msg, flags in items[:limit]:
            raw = msg.as_bytes()
            out.append(summarize(raw[:snippet_bytes], uid=key, mailbox=mailbox, flags=flags,
                                 size=len(raw), internal_date=mdate))
        return out

    def fetch_raw(self, mailbox, uid):
        folder = self._folder(mailbox)
        try:
            msg = folder.get_message(uid)
        except KeyError:
            raise BackendError(f"Message {uid} not found in {mailbox}") from None
        return msg.as_bytes(), self._flags(msg)

    def _update(self, mailbox, uids, flags, add: bool):
        unsupported = [f for f in flags if f not in _FLAG_TO_MAILDIR]
        if unsupported:
            raise BackendError(
                "Labels/keywords can't be stored in Evolution's local Maildir folders "
                f"from outside Evolution: {', '.join(unsupported)}"
            )
        folder = self._folder(mailbox)
        chars = "".join(_FLAG_TO_MAILDIR[f] for f in flags)
        for uid in uids:
            try:
                msg = folder.get_message(uid)
            except KeyError:
                raise BackendError(f"Message {uid} not found in {mailbox}") from None
            if add:
                msg.add_flag(chars)
                if "S" in chars and msg.get_subdir() == "new":
                    msg.set_subdir("cur")
            else:
                msg.remove_flag(chars)
            folder[uid] = msg

    def add_flags(self, mailbox, uids, flags):
        self._update(mailbox, uids, flags, True)

    def remove_flags(self, mailbox, uids, flags):
        self._update(mailbox, uids, flags, False)

    def move(self, mailbox, uids, target):
        src = self._folder(mailbox)
        dst = self._folder(target)
        for uid in uids:
            try:
                msg = src.get_message(uid)
            except KeyError:
                raise BackendError(f"Message {uid} not found in {mailbox}") from None
            dst.add(msg)
            src.remove(uid)

    def append_draft(self, folder, raw):
        try:
            dst = self._folder(folder)
        except BackendError:
            dst = self.root.add_folder(folder)
        msg = mb.MaildirMessage(raw)
        msg.set_subdir("cur")
        msg.set_flags("DS")
        dst.add(msg)

"""Mail operations with the safety checks the MCP tools rely on.

* Only mailboxes listed in an account's ``mailboxes`` can be read or changed.
* Messages can only be moved to ``mailboxes`` or ``move_targets``.
* Drafts are only appended to the account's drafts folder.
* There is no send and no delete.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

from .backends.base import BackendError, MailBackend
from .config import AccountConfig, Config, label_keyword
from .credentials import resolve_password
from .mail import attachments, body_text, build_draft, parse_bytes
from .priority import score_message
from .rules import first_match


class PermissionDenied(PermissionError):
    pass


def open_backend(acct: AccountConfig) -> MailBackend:
    if acct.type == "maildir":
        from .backends.maildir import MaildirBackend

        return MaildirBackend(acct.path)  # type: ignore[arg-type]
    if acct.type == "graph":
        from .backends.graph import GraphBackend
        from .msauth import MicrosoftAuth

        auth = MicrosoftAuth(acct.name, acct.client_id or "", acct.tenant)
        return GraphBackend(auth.access_token)
    from .backends.imap import ImapBackend

    password = resolve_password(
        account_name=acct.name,
        password_command=acct.password_command,
        password_env=acct.password_env,
        evolution_uid=acct.evolution_uid,
        evolution_flatpak=acct.evolution_flatpak,
    )
    return ImapBackend(acct.host, acct.port, acct.user, password, acct.security)  # type: ignore[arg-type]


class MailService:
    def __init__(self, config: Config, backend_factory=open_backend):
        self.config = config
        self._factory = backend_factory

    # -- plumbing -------------------------------------------------------------
    @contextmanager
    def _backend(self, account: str) -> Iterator[tuple[AccountConfig, MailBackend]]:
        acct = self.config.account(account)
        backend = self._factory(acct)
        try:
            yield acct, backend
        finally:
            backend.close()

    @staticmethod
    def _check_mailbox(acct: AccountConfig, mailbox: str) -> str:
        for allowed in acct.mailboxes:
            if allowed.lower() == mailbox.lower():
                return allowed
        raise PermissionDenied(
            f"Mailbox '{mailbox}' is not selected for account '{acct.name}'. "
            f"Selected mailboxes: {', '.join(acct.mailboxes)}"
        )

    @staticmethod
    def _check_target(acct: AccountConfig, target: str) -> str:
        for allowed in acct.allowed_targets():
            if allowed.lower() == target.lower():
                return allowed
        raise PermissionDenied(
            f"'{target}' is not an allowed destination for account '{acct.name}'. "
            f"Allowed: {', '.join(sorted(acct.allowed_targets()))}"
        )

    def _my_addresses(self, acct: AccountConfig) -> list[str]:
        return [a for a in (acct.address, acct.user) if a and "@" in a]

    # -- read -----------------------------------------------------------------
    def list_accounts(self) -> list[dict]:
        return [
            {
                "name": a.name,
                "type": a.type,
                "address": a.address,
                "selected_mailboxes": a.mailboxes,
                "move_targets": a.move_targets,
                "drafts_folder": a.drafts_folder,
                "labels_supported": a.type in ("imap", "graph"),
            }
            for a in self.config.accounts.values()
        ]

    def list_mailboxes(self, account: str) -> dict:
        with self._backend(account) as (acct, be):
            existing = be.list_mailboxes()
        lower = {m.lower() for m in existing}
        return {
            "selected": [{"name": m, "exists": m.lower() in lower} for m in acct.mailboxes],
            "move_targets": [{"name": m, "exists": m.lower() in lower} for m in acct.move_targets],
            "drafts_folder": {"name": acct.drafts_folder, "exists": acct.drafts_folder.lower() in lower},
            "all_on_server": existing,
        }

    def _scored(self, account: str, mailbox: str, *, unread_only=False, flagged_only=False,
                since_days: int | None = None, limit: int = 30, query: str | None = None):
        limit = max(1, min(limit, 500))
        since = datetime.now(timezone.utc) - timedelta(days=since_days) if since_days else None
        with self._backend(account) as (acct, be):
            mailbox = self._check_mailbox(acct, mailbox)
            fetch_limit = min(limit * 4, 2000) if query else limit
            msgs = be.fetch_summaries(mailbox, unread_only=unread_only, flagged_only=flagged_only,
                                      since=since, limit=fetch_limit,
                                      snippet_bytes=self.config.snippet_bytes)
        if query:
            q = query.lower()
            msgs = [m for m in msgs if q in m.subject.lower() or q in m.from_.lower() or q in m.snippet.lower()]
        mine = self._my_addresses(acct)
        return [(m, score_message(m, self.config.priority, mine)) for m in msgs[:limit]]

    def list_messages(self, account: str, mailbox: str, *, unread_only=False, flagged_only=False,
                      since_days: int | None = None, limit: int = 30, query: str | None = None,
                      with_priority: bool = True) -> list[dict]:
        out = []
        for m, p in self._scored(account, mailbox, unread_only=unread_only, flagged_only=flagged_only,
                                 since_days=since_days, limit=limit, query=query):
            d = m.as_dict()
            if with_priority:
                d["priority"] = {"score": p.score, "bucket": p.bucket, "reasons": p.reasons}
            out.append(d)
        return out

    def get_message(self, account: str, mailbox: str, uid: str, max_chars: int = 20000) -> dict:
        with self._backend(account) as (acct, be):
            mailbox = self._check_mailbox(acct, mailbox)
            raw, flags = be.fetch_raw(mailbox, uid)
        msg = parse_bytes(raw)
        text = body_text(msg)
        return {
            "uid": uid,
            "mailbox": mailbox,
            "from": str(msg.get("from", "")),
            "to": str(msg.get("to", "")),
            "cc": str(msg.get("cc", "")),
            "reply_to": str(msg.get("reply-to", "")),
            "date": str(msg.get("date", "")),
            "subject": str(msg.get("subject", "")),
            "message_id": str(msg.get("message-id", "")),
            "flags": sorted(flags),
            "attachments": attachments(msg),
            "body": text[:max_chars],
            "truncated": len(text) > max_chars,
        }

    # -- prioritize -------------------------------------------------------------
    def prioritize(self, account: str, mailbox: str, *, limit: int = 50, unread_only: bool = True,
                   since_days: int | None = 30, apply: bool = False) -> dict:
        msgs = self.list_messages(account, mailbox, unread_only=unread_only, since_days=since_days,
                                  limit=limit, with_priority=True)
        msgs.sort(key=lambda d: d["priority"]["score"], reverse=True)
        applied = None
        if apply:
            applied = {}
            # "normal" is left untouched so labels the user set by hand are kept.
            for bucket in ("high", "low"):
                uids = [d["uid"] for d in msgs if d["priority"]["bucket"] == bucket]
                if uids:
                    self.set_priority(account, mailbox, uids, bucket)
                    applied[bucket] = len(uids)
        counts = {b: sum(1 for d in msgs if d["priority"]["bucket"] == b) for b in ("high", "normal", "low")}
        return {"mailbox": mailbox, "counts": counts, "applied": applied, "messages": msgs}

    def set_priority(self, account: str, mailbox: str, uids: list[str], priority: str) -> dict:
        if priority not in ("high", "normal", "low"):
            raise ValueError("priority must be high, normal or low")
        pc = self.config.priority
        high = [label_keyword(l) for l in pc.high_labels]
        low = [label_keyword(l) for l in pc.low_labels]
        with self._backend(account) as (acct, be):
            mailbox = self._check_mailbox(acct, mailbox)
            add: list[str] = []
            remove: list[str] = []
            if be.supports_keywords:
                if priority == "high":
                    add, remove = high, low
                elif priority == "low":
                    add, remove = low, high
                else:
                    remove = high + low
            if pc.flag_high:
                (add if priority == "high" else remove).append("\\Flagged")
            remove = [f for f in remove if f not in add]
            if add:
                be.add_flags(mailbox, uids, add)
            if remove:
                be.remove_flags(mailbox, uids, remove)
        return {"updated": len(uids), "priority": priority, "added": add, "removed": remove}

    # -- labels / flags ---------------------------------------------------------
    def set_labels(self, account: str, mailbox: str, uids: list[str], add: list[str] | None = None,
                   remove: list[str] | None = None) -> dict:
        add_kw = [label_keyword(l) for l in (add or [])]
        rem_kw = [label_keyword(l) for l in (remove or [])]
        with self._backend(account) as (acct, be):
            mailbox = self._check_mailbox(acct, mailbox)
            if not be.supports_keywords and (add_kw or rem_kw):
                raise BackendError(
                    "This account's folders can't store Evolution labels from outside Evolution "
                    "(local Maildir). Use set_flags or set_priority instead."
                )
            if add_kw:
                be.add_flags(mailbox, uids, add_kw)
            if rem_kw:
                be.remove_flags(mailbox, uids, rem_kw)
        return {"updated": len(uids), "added": add_kw, "removed": rem_kw}

    def set_flags(self, account: str, mailbox: str, uids: list[str], *, read: bool | None = None,
                  flagged: bool | None = None) -> dict:
        with self._backend(account) as (acct, be):
            mailbox = self._check_mailbox(acct, mailbox)
            changes = {}
            for value, flag, key in ((read, "\\Seen", "read"), (flagged, "\\Flagged", "flagged")):
                if value is None:
                    continue
                (be.add_flags if value else be.remove_flags)(mailbox, uids, [flag])
                changes[key] = value
        return {"updated": len(uids), "changes": changes}

    # -- sorting ----------------------------------------------------------------
    def move_messages(self, account: str, mailbox: str, uids: list[str], target: str) -> dict:
        with self._backend(account) as (acct, be):
            mailbox = self._check_mailbox(acct, mailbox)
            target = self._check_target(acct, target)
            if target.lower() == mailbox.lower():
                raise ValueError("Source and target mailbox are the same")
            be.move(mailbox, uids, target)
        return {"moved": len(uids), "from": mailbox, "to": target}

    def apply_rules(self, account: str, mailbox: str, *, dry_run: bool = True, limit: int = 200,
                    unread_only: bool = False, since_days: int | None = None) -> dict:
        acct = self.config.account(account)
        rules = self.config.rules
        if not rules:
            return {"dry_run": dry_run, "planned": [], "note": "No [[rules]] in the config file."}
        scored = self._scored(account, mailbox, unread_only=unread_only, since_days=since_days, limit=limit)
        plan = []
        for m, p in scored:
            rule = first_match(rules, m, account=account, priority=p.bucket)
            if rule:
                if rule.move_to:
                    self._check_target(acct, rule.move_to)
                plan.append({"uid": m.uid, "subject": m.subject, "from": m.from_, "rule": rule.name,
                             "move_to": rule.move_to, "add_labels": rule.add_labels,
                             "mark_read": rule.mark_read, "flag": rule.flag})
        if not dry_run and plan:
            by_rule: dict[str, list[dict]] = {}
            for item in plan:
                by_rule.setdefault(item["rule"], []).append(item)
            for rule in rules:
                items = by_rule.get(rule.name)
                if not items:
                    continue
                uids = [i["uid"] for i in items]
                if rule.add_labels and acct.type in ("imap", "graph"):
                    self.set_labels(account, mailbox, uids, add=rule.add_labels)
                if rule.mark_read or rule.flag:
                    self.set_flags(account, mailbox, uids, read=True if rule.mark_read else None,
                                   flagged=True if rule.flag else None)
                if rule.move_to:
                    self.move_messages(account, mailbox, uids, rule.move_to)
        return {"dry_run": dry_run, "matched": len(plan), "scanned": len(scored), "planned": plan}

    # -- drafts -----------------------------------------------------------------
    def create_draft(self, account: str, *, to: list[str] | None = None, subject: str = "", body: str,
                     cc: list[str] | None = None, bcc: list[str] | None = None,
                     reply_to_uid: str | None = None, reply_mailbox: str | None = None,
                     reply_all: bool = False, quote_original: bool = True) -> dict:
        with self._backend(account) as (acct, be):
            original = None
            if reply_to_uid:
                if not reply_mailbox:
                    raise ValueError("reply_mailbox is required together with reply_to_uid")
                reply_mailbox = self._check_mailbox(acct, reply_mailbox)
                raw, _ = be.fetch_raw(reply_mailbox, reply_to_uid)
                original = parse_bytes(raw)
            elif not to:
                raise ValueError("A new draft needs at least one recipient in 'to'")
            draft = build_draft(
                from_address=acct.address, from_name=acct.full_name, to=to or [], subject=subject,
                body=body, cc=cc, bcc=bcc, identity_uid=acct.identity_uid, reply_to_message=original,
                reply_all=reply_all, quote_original=quote_original,
            )
            be.append_draft(acct.drafts_folder, draft.as_bytes())
        return {
            "saved_to": acct.drafts_folder,
            "to": draft.get("To", ""),
            "cc": draft.get("Cc", ""),
            "subject": draft.get("Subject", ""),
            "message_id": draft.get("Message-ID", ""),
            "note": "Saved as a draft only. Open it from the Drafts folder in Evolution to review and send.",
        }

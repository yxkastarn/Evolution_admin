"""Microsoft Graph backend for Microsoft 365 / Outlook.com mailboxes.

Used for accounts that Evolution reaches through its ``microsoft365`` backend.
Changes are made on the server and show up in Evolution after it syncs.

Mapping to the IMAP-style interface:
* ``\\Seen``    -> ``isRead``
* ``\\Flagged`` -> ``flag.flagStatus``
* label keywords (``$Labelimportant`` ...) -> Outlook categories ("Important" ...)
* folder names: ``INBOX``/``Drafts``/``Archive`` map to the well-known folders
  (whatever their display language), others use display names, with ``/``
  between parent and child folders (``Inbox/Projects``).
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import formataddr

from .. import imap_utf7
from ..config import EVOLUTION_LABELS
from ..mail import MessageSummary
from .base import BackendError, MailBackend

GRAPH = "https://graph.microsoft.com/v1.0"
WELL_KNOWN = {"inbox": "inbox", "drafts": "drafts", "archive": "archive", "sentitems": "sentitems",
              "sent": "sentitems", "junkemail": "junkemail", "junk": "junkemail",
              "deleteditems": "deleteditems", "trash": "deleteditems"}
SELECT = ("id,subject,from,toRecipients,ccRecipients,receivedDateTime,isRead,flag,categories,"
          "importance,bodyPreview,internetMessageId,internetMessageHeaders,conversationId")
HEADER_NAMES = {"list-id", "list-unsubscribe", "precedence", "auto-submitted", "x-priority",
                "importance", "priority", "in-reply-to", "references", "reply-to"}


def keyword_to_category(keyword: str) -> str:
    for name, kw in EVOLUTION_LABELS.items():
        if kw.lower() == keyword.lower():
            return {"todo": "To Do"}.get(name, name.capitalize())
    return imap_utf7.decode(keyword).replace("_", " ").strip()


def category_to_keyword(category: str) -> str:
    from ..config import label_keyword

    return label_keyword(category.replace(" ", "") if category.lower() == "to do" else category)


def _addr(entry: dict | None) -> str:
    ea = (entry or {}).get("emailAddress", {})
    name, address = ea.get("name"), ea.get("address") or ""
    return formataddr((name, address)) if name and name != address else address


class GraphBackend(MailBackend):
    supports_keywords = True

    def __init__(self, token_provider, base_url: str = GRAPH, timeout: float = 60.0):
        self._token = token_provider
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self._folders: dict[str, str] | None = None

    # -- HTTP -------------------------------------------------------------------
    def _request(self, method: str, path: str, body=None, *, raw: bool = False,
                 content_type: str = "application/json") -> dict | bytes | None:
        url = path if path.startswith("http") else f"{self.base}{path}"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self._token()}",
            "Content-Type": content_type,
            "Accept": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            try:
                detail = json.loads(detail)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                pass
            raise BackendError(f"Microsoft Graph {method} {path.split('?')[0]} failed ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise BackendError(f"Cannot reach Microsoft Graph: {exc}") from exc
        if raw:
            return payload
        return json.loads(payload) if payload else None

    def _paged(self, path: str, limit: int | None = None) -> list[dict]:
        items: list[dict] = []
        url: str | None = path
        while url and (limit is None or len(items) < limit):
            page = self._request("GET", url) or {}
            items.extend(page.get("value", []))
            url = page.get("@odata.nextLink")
        return items[:limit] if limit else items

    # -- folders ----------------------------------------------------------------
    def _load_folders(self) -> dict[str, str]:
        if self._folders is not None:
            return self._folders
        folders: dict[str, str] = {}

        def walk(path: str, prefix: str) -> None:
            for f in self._paged(f"{path}?$top=100&$select=id,displayName,childFolderCount"):
                name = f"{prefix}{f['displayName']}"
                folders[name] = f["id"]
                if f.get("childFolderCount"):
                    walk(f"/me/mailFolders/{f['id']}/childFolders", name + "/")

        walk("/me/mailFolders", "")
        self._folders = folders
        return folders

    def _folder_id(self, name: str) -> str:
        key = name.strip().lower()
        if key in WELL_KNOWN:
            return WELL_KNOWN[key]
        folders = self._load_folders()
        for display, fid in folders.items():
            if display.lower() == key:
                return fid
        raise BackendError(f"Folder not found: {name}")

    def list_mailboxes(self) -> list[str]:
        names = set(self._load_folders())
        return sorted(names | {"INBOX", "Drafts", "Archive"})

    # -- messages ---------------------------------------------------------------
    def _summary(self, m: dict, mailbox: str) -> MessageSummary:
        flags = set()
        if m.get("isRead"):
            flags.add("\\Seen")
        if (m.get("flag") or {}).get("flagStatus") == "flagged":
            flags.add("\\Flagged")
        flags |= {category_to_keyword(c) for c in m.get("categories") or []}
        headers = {h["name"].lower(): h["value"] for h in m.get("internetMessageHeaders") or []
                   if h.get("name", "").lower() in HEADER_NAMES}
        if m.get("importance") == "high":
            headers.setdefault("importance", "high")
        elif m.get("importance") == "low":
            headers.setdefault("importance", "low")
        date = None
        if m.get("receivedDateTime"):
            date = datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
        sender = _addr(m.get("from"))
        return MessageSummary(
            uid=m["id"], mailbox=mailbox, subject=m.get("subject") or "",
            from_=sender, from_address=((m.get("from") or {}).get("emailAddress", {}).get("address") or "").lower(),
            to=[_addr(r) for r in m.get("toRecipients") or []],
            cc=[_addr(r) for r in m.get("ccRecipients") or []],
            date=date, message_id=m.get("internetMessageId"), flags=flags,
            snippet=(m.get("bodyPreview") or "")[:600], headers=headers,
        )

    def fetch_summaries(self, mailbox, *, unread_only=False, flagged_only=False, since=None,
                        limit=50, snippet_bytes=20000) -> list[MessageSummary]:
        fid = self._folder_id(mailbox)
        # Graph requires the $orderby property to appear first in $filter.
        start = (since or datetime(1900, 1, 1, tzinfo=timezone.utc)).astimezone(timezone.utc)
        filters = [f"receivedDateTime ge {start.strftime('%Y-%m-%dT%H:%M:%SZ')}"]
        if unread_only:
            filters.append("isRead eq false")
        if flagged_only:
            filters.append("flag/flagStatus eq 'flagged'")
        query = urllib.parse.urlencode({
            "$select": SELECT, "$top": str(min(limit, 100)), "$orderby": "receivedDateTime desc",
            "$filter": " and ".join(filters),
        }, safe="$,/':", quote_via=urllib.parse.quote)
        items = self._paged(f"/me/mailFolders/{fid}/messages?{query}", limit=limit)
        return [self._summary(m, mailbox) for m in items]

    def fetch_raw(self, mailbox, uid):
        raw = self._request("GET", f"/me/messages/{urllib.parse.quote(uid, safe='')}/$value", raw=True)
        meta = self._request("GET", f"/me/messages/{urllib.parse.quote(uid, safe='')}?$select=isRead,flag,categories")
        return raw, self._summary({"id": uid, **(meta or {})}, mailbox).flags

    def _patch_each(self, uids: list[str], build) -> None:
        if not uids:
            raise BackendError("No message ids given")
        for uid in uids:
            path = f"/me/messages/{urllib.parse.quote(uid, safe='')}"
            body = build(path)
            if body:
                self._request("PATCH", path, body)

    def _update(self, uids, flags, add: bool):
        def build(path):
            body: dict = {}
            if "\\Seen" in flags:
                body["isRead"] = add
            if "\\Flagged" in flags:
                body["flag"] = {"flagStatus": "flagged" if add else "notFlagged"}
            keywords = [f for f in flags if not f.startswith("\\")]
            if keywords:
                current = (self._request("GET", f"{path}?$select=categories") or {}).get("categories") or []
                wanted = {k.lower() for k in keywords}
                if add:
                    have = {category_to_keyword(c).lower() for c in current}
                    body["categories"] = current + [keyword_to_category(k) for k in keywords
                                                    if k.lower() not in have]
                else:
                    body["categories"] = [c for c in current if category_to_keyword(c).lower() not in wanted]
            return body

        self._patch_each(uids, build)

    def add_flags(self, mailbox, uids, flags):
        self._update(uids, flags, True)

    def remove_flags(self, mailbox, uids, flags):
        self._update(uids, flags, False)

    def move(self, mailbox, uids, target):
        dest = self._folder_id(target)
        for uid in uids:
            self._request("POST", f"/me/messages/{urllib.parse.quote(uid, safe='')}/move", {"destinationId": dest})

    def append_draft(self, folder, raw):
        # Graph creates a draft from base64 MIME posted as text/plain (in the Drafts folder).
        created = self._request("POST", "/me/messages", base64.b64encode(raw), content_type="text/plain")
        if folder.strip().lower() not in ("drafts", "") and created and created.get("id"):
            self._request("POST", f"/me/messages/{created['id']}/move", {"destinationId": self._folder_id(folder)})

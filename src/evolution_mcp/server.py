"""MCP server exposing Evolution mail tools."""

from __future__ import annotations

import functools
import imaplib
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .backends.base import BackendError
from .config import Config, ConfigError, load_config
from .credentials import CredentialError
from .service import MailService, PermissionDenied

INSTRUCTIONS = """\
Tools for the GNOME Evolution mail client. They work only in the mailboxes the
user selected in the config file (see list_accounts).

Typical triage flow:
1. list_accounts -> pick account and mailbox.
2. prioritize_mailbox to get scored messages with reasons. Read anything unclear
   with get_message and override with set_priority when you disagree.
3. Sort with move_messages (only to allowed targets) or apply_sort_rules
   (always run with dry_run=true first and show the plan to the user).
4. For messages that need an answer, write a reply with create_draft. Drafts are
   saved to the Drafts folder; nothing is ever sent. The user reviews and sends
   from Evolution.
Labels map to Evolution's labels: important, work, personal, todo, later.
"""

_service: MailService | None = None
_config_path: str | None = None


def _svc() -> MailService:
    global _service
    if _service is None:
        _service = MailService(load_config(_config_path))
    return _service


def _safe(fn):
    """Turn expected errors into readable tool errors instead of tracebacks."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ConfigError, CredentialError, BackendError, PermissionDenied, ValueError, OSError,
                imaplib.IMAP4.error) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
MOVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


REVIEW_NOTE = """
REVIEW MODE: this server was started with --review-only. You can read, score
and write drafts, and preview sorting, but not move messages or change
labels/flags. Present your proposed changes to the user instead.
"""

MODIFYING_TOOLS = {"set_priority", "set_labels", "set_flags", "move_messages"}


def triage_prompt(account: str, mailbox: str = "INBOX", *, review_only: bool = False,
                  language: str | None = None, interactive: bool = True) -> str:
    steps = [
        f"Triage the '{mailbox}' mailbox of account '{account}' in Evolution.",
        "1. Call prioritize_mailbox (apply=false) and review the scores; read unclear messages "
        "with get_message.",
        "2. Present a short table: high / normal / low with one line per message and why.",
        "3. Preview sorting with apply_sort_rules (dry_run=true) and suggest moves for messages "
        "no rule covers.",
        "4. For each message that needs my reply, write a concise draft with create_draft "
        "(reply_to_uid + reply_mailbox) in the language of the original message. Never invent "
        "facts, dates or commitments; leave [placeholders] where you need my input.",
    ]
    if review_only:
        steps.append("5. Do not try to move messages or change labels; list the changes you recommend.")
    elif interactive:
        steps.append("5. Ask me before moving anything; after I confirm, apply priorities with "
                     "set_priority and moves with move_messages.")
    else:
        steps.append("5. Apply priorities with set_priority. Only move messages that a sorting rule "
                     "matched (apply_sort_rules with dry_run=false).")
    if language:
        steps.append(f"Write your summary to me in {language}.")
    return "\n".join(steps)


def build_server(config_path: str | None = None, service: MailService | None = None,
                 review_only: bool = False) -> MCPServer:
    global _config_path, _service
    _config_path = config_path
    if service is not None:
        _service = service

    mcp = MCPServer(name="evolution-mail", instructions=INSTRUCTIONS + (REVIEW_NOTE if review_only else ""),
                    version="0.2.0")

    def _no_changes(what: str):
        if review_only:
            raise ToolError(f"{what} is disabled in review mode (server started with --review-only)")

    @mcp.tool(annotations=READ)
    @_safe
    def list_accounts() -> list[dict[str, Any]]:
        """List configured mail accounts with their selected mailboxes, allowed move targets and drafts folder."""
        return _svc().list_accounts()

    @mcp.tool(annotations=READ)
    @_safe
    def list_mailboxes(account: str) -> dict[str, Any]:
        """Show which selected mailboxes/targets exist on the server, plus every folder name found."""
        return _svc().list_mailboxes(account)

    @mcp.tool(annotations=READ)
    @_safe
    def list_messages(
        account: str,
        mailbox: str,
        unread_only: bool = False,
        flagged_only: bool = False,
        since_days: int | None = None,
        limit: int = 30,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        """List messages newest first with a snippet and a priority score.

        query filters on subject, sender and snippet (case-insensitive).
        """
        return _svc().list_messages(account, mailbox, unread_only=unread_only, flagged_only=flagged_only,
                                    since_days=since_days, limit=limit, query=query)

    @mcp.tool(annotations=READ)
    @_safe
    def get_message(account: str, mailbox: str, uid: str, max_chars: int = 20000) -> dict[str, Any]:
        """Read one message: headers, plain-text body and attachment list. Does not mark it as read."""
        return _svc().get_message(account, mailbox, uid, max_chars=max_chars)

    @mcp.tool(annotations=WRITE)
    @_safe
    def prioritize_mailbox(
        account: str,
        mailbox: str,
        limit: int = 50,
        unread_only: bool = True,
        since_days: int | None = 30,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Score messages (0-100) into high/normal/low with reasons, highest first.

        With apply=true, high messages get the configured high labels (default:
        Important + flag) and low messages the low labels (default: Later).
        """
        if apply:
            _no_changes("apply=true")
        return _svc().prioritize(account, mailbox, limit=limit, unread_only=unread_only,
                                 since_days=since_days, apply=apply)

    @mcp.tool(annotations=WRITE)
    @_safe
    def set_priority(account: str, mailbox: str, uids: list[str], priority: str) -> dict[str, Any]:
        """Set priority high, normal or low on messages (applies/removes the priority labels and flag)."""
        return _svc().set_priority(account, mailbox, uids, priority)

    @mcp.tool(annotations=WRITE)
    @_safe
    def set_labels(
        account: str, mailbox: str, uids: list[str], add: list[str] | None = None,
        remove: list[str] | None = None,
    ) -> dict[str, Any]:
        """Add/remove Evolution labels (important, work, personal, todo, later, or a custom label name)."""
        return _svc().set_labels(account, mailbox, uids, add=add, remove=remove)

    @mcp.tool(annotations=WRITE)
    @_safe
    def set_flags(
        account: str, mailbox: str, uids: list[str], read: bool | None = None, flagged: bool | None = None
    ) -> dict[str, Any]:
        """Mark messages read/unread and/or flagged/unflagged."""
        return _svc().set_flags(account, mailbox, uids, read=read, flagged=flagged)

    @mcp.tool(annotations=MOVE)
    @_safe
    def move_messages(account: str, mailbox: str, uids: list[str], target: str) -> dict[str, Any]:
        """Move messages to another folder. Target must be a selected mailbox or an allowed move target."""
        return _svc().move_messages(account, mailbox, uids, target)

    @mcp.tool(annotations=MOVE)
    @_safe
    def apply_sort_rules(
        account: str,
        mailbox: str,
        dry_run: bool = True,
        limit: int = 200,
        unread_only: bool = False,
        since_days: int | None = None,
    ) -> dict[str, Any]:
        """Run the sorting rules from the config file. Defaults to dry_run=true, which only returns the plan."""
        if not dry_run:
            _no_changes("dry_run=false")
        return _svc().apply_rules(account, mailbox, dry_run=dry_run, limit=limit,
                                  unread_only=unread_only, since_days=since_days)

    @mcp.tool(annotations=WRITE)
    @_safe
    def create_draft(
        account: str,
        body: str,
        to: list[str] | None = None,
        subject: str = "",
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        reply_to_uid: str | None = None,
        reply_mailbox: str | None = None,
        reply_all: bool = False,
        quote_original: bool = True,
    ) -> dict[str, Any]:
        """Save an email draft in the account's Drafts folder. Never sends.

        For a reply, pass reply_to_uid and reply_mailbox: recipients, "Re:" subject,
        threading headers and the quoted original are filled in automatically.
        """
        return _svc().create_draft(account, to=to, subject=subject, body=body, cc=cc, bcc=bcc,
                                   reply_to_uid=reply_to_uid, reply_mailbox=reply_mailbox,
                                   reply_all=reply_all, quote_original=quote_original)

    @mcp.prompt()
    def triage(account: str, mailbox: str = "INBOX") -> str:
        """Prioritize a mailbox, propose sorting, and draft replies for messages that need one."""
        return triage_prompt(account, mailbox, review_only=review_only)

    if review_only:
        for name in MODIFYING_TOOLS:
            mcp.remove_tool(name)
    return mcp


def run(config_path: str | None = None, review_only: bool = False) -> None:
    build_server(config_path, review_only=review_only).run("stdio")

"""Backend interface shared by IMAP and Maildir."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from ..mail import MessageSummary


class BackendError(RuntimeError):
    pass


class MailBackend(ABC):
    supports_keywords: bool = True

    @abstractmethod
    def list_mailboxes(self) -> list[str]: ...

    @abstractmethod
    def fetch_summaries(
        self,
        mailbox: str,
        *,
        unread_only: bool = False,
        flagged_only: bool = False,
        since: datetime | None = None,
        limit: int = 50,
        snippet_bytes: int = 20000,
    ) -> list[MessageSummary]:
        """Newest first."""

    @abstractmethod
    def fetch_raw(self, mailbox: str, uid: str) -> tuple[bytes, set[str]]: ...

    @abstractmethod
    def add_flags(self, mailbox: str, uids: list[str], flags: list[str]) -> None: ...

    @abstractmethod
    def remove_flags(self, mailbox: str, uids: list[str], flags: list[str]) -> None: ...

    @abstractmethod
    def move(self, mailbox: str, uids: list[str], target: str) -> None: ...

    @abstractmethod
    def append_draft(self, folder: str, raw: bytes) -> None: ...

    def close(self) -> None:  # pragma: no cover - default no-op
        pass

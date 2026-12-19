from __future__ import annotations

import mailbox
import textwrap
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

import pytest


def make_message(subject: str, sender: str, to: str = "me@example.com", body: str = "Hello",
                 headers: dict | None = None, html: str | None = None) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="example.org")
    for k, v in (headers or {}).items():
        msg[k] = v
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg.as_bytes()


SAMPLE = [
    ("URGENT: contract needs signature today", "Boss <boss@example.com>", {}),
    ("Weekly newsletter #42", "News <news@shop.example>",
     {"List-Id": "<news.shop.example>", "List-Unsubscribe": "<mailto:u@shop.example>"}),
    ("Lunch on Friday?", "Anna <anna@friends.example>", {}),
    ("Your password was changed", "noreply@service.example", {"Auto-Submitted": "auto-generated"}),
]


@pytest.fixture
def maildir_root(tmp_path: Path) -> Path:
    root = tmp_path / "local"
    md = mailbox.Maildir(str(root), create=True)
    md.add_folder("Drafts")
    md.add_folder("Newsletters")
    md.add_folder("Archive")
    for subject, sender, headers in SAMPLE:
        md.add(mailbox.MaildirMessage(make_message(subject, sender, headers=headers)))
    return root


@pytest.fixture
def maildir_config(tmp_path: Path, maildir_root: Path) -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(textwrap.dedent(f"""
        [general]
        evolution_config_dir = "{tmp_path / 'noevo'}"

        [priority]
        vip_senders = ["boss@example.com"]

        [[accounts]]
        name = "local"
        type = "maildir"
        path = "{maildir_root}"
        address = "me@example.com"
        mailboxes = ["Inbox"]
        move_targets = ["Newsletters", "Archive"]

        [[rules]]
        name = "Newsletters"
        is_mailing_list = true
        move_to = "Newsletters"
    """))
    return cfg

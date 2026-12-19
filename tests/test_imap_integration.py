"""Integration tests against a real IMAP server.

Run with a throwaway account, e.g. a local Dovecot:

    EVOLUTION_MCP_TEST_IMAP=127.0.0.1:10143 \\
    EVOLUTION_MCP_TEST_USER=me@example.com EVOLUTION_MCP_TEST_PASSWORD=secret pytest

The tests create and delete folders and messages in that account.
"""

from __future__ import annotations

import imaplib
import os
import textwrap
import uuid

import pytest

from evolution_mcp.backends.imap import quote_mailbox
from evolution_mcp.config import load_config
from evolution_mcp.service import MailService

from .conftest import SAMPLE, make_message

SERVER = os.environ.get("EVOLUTION_MCP_TEST_IMAP")
pytestmark = pytest.mark.skipif(not SERVER, reason="EVOLUTION_MCP_TEST_IMAP not set")


@pytest.fixture
def imap_env(tmp_path, monkeypatch):
    host, port = SERVER.rsplit(":", 1)
    user = os.environ["EVOLUTION_MCP_TEST_USER"]
    monkeypatch.setenv("EVOLUTION_MCP_TEST_PW", os.environ["EVOLUTION_MCP_TEST_PASSWORD"])
    tag = uuid.uuid4().hex[:6]
    inbox, news, drafts = f"Test-{tag}", f"Nyhetsbrev-Å-{tag}", f"Utkast-{tag}"
    conn = imaplib.IMAP4(host, int(port))
    conn.login(user, os.environ["EVOLUTION_MCP_TEST_PASSWORD"])
    for box in (inbox, news, drafts):
        conn.create(quote_mailbox(box))
    for subject, sender, headers in SAMPLE:
        conn.append(quote_mailbox(inbox), None, None, make_message(subject, sender, to=user, headers=headers))
    cfg = tmp_path / "config.toml"
    cfg.write_text(textwrap.dedent(f"""
        [general]
        evolution_config_dir = "{tmp_path / 'noevo'}"
        [priority]
        vip_senders = ["boss@example.com"]
        [[accounts]]
        name = "test"
        type = "imap"
        host = "{host}"
        port = {port}
        security = "none"
        user = "{user}"
        password_env = "EVOLUTION_MCP_TEST_PW"
        mailboxes = ["{inbox}"]
        move_targets = ["{news}"]
        drafts_folder = "{drafts}"
        [[rules]]
        name = "news"
        is_mailing_list = true
        move_to = "{news}"
        add_labels = ["later"]
    """))
    yield MailService(load_config(cfg)), conn, inbox, news, drafts
    for box in (inbox, news, drafts):
        conn.delete(quote_mailbox(box))
    conn.logout()


def _flags(conn, box, uid):
    conn.select(quote_mailbox(box), readonly=True)
    typ, data = conn.uid("FETCH", uid, "(FLAGS)")
    return data[0].decode()


def test_full_flow(imap_env):
    svc, conn, inbox, news, drafts = imap_env

    boxes = svc.list_mailboxes("test")
    assert all(b["exists"] for b in boxes["selected"] + boxes["move_targets"])
    assert boxes["drafts_folder"]["exists"]

    result = svc.prioritize("test", inbox, unread_only=True, since_days=7, apply=True)
    assert result["counts"]["high"] == 1
    top = result["messages"][0]
    assert top["subject"].startswith("URGENT")
    flags = _flags(conn, inbox, top["uid"])
    assert "$Labelimportant" in flags and "\\Flagged" in flags
    assert "\\Seen" not in flags  # reading must not mark messages as read

    lunch = svc.list_messages("test", inbox, query="lunch")[0]
    svc.set_labels("test", inbox, [lunch["uid"]], add=["personal", "Följ upp"])
    labels = svc.list_messages("test", inbox, query="lunch")[0]["labels"]
    assert "personal" in labels and "f&APY-lj_upp" not in labels and "följ_upp" in labels

    plan = svc.apply_rules("test", inbox)
    assert plan["matched"] == 1 and plan["dry_run"]
    svc.apply_rules("test", inbox, dry_run=False)
    assert len(svc.list_messages("test", inbox)) == 3
    conn.select(quote_mailbox(news), readonly=True)
    typ, data = conn.uid("SEARCH", "KEYWORD", "$Labellater")
    assert len(data[0].split()) == 1

    res = svc.create_draft("test", body="Friday works.", reply_to_uid=lunch["uid"], reply_mailbox=inbox)
    assert res["saved_to"] == drafts
    conn.select(quote_mailbox(drafts), readonly=True)
    typ, data = conn.uid("SEARCH", "DRAFT")
    assert len(data[0].split()) == 1

    full = svc.get_message("test", inbox, lunch["uid"])
    assert full["subject"] == "Lunch on Friday?"

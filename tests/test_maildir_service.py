from __future__ import annotations

import mailbox

import pytest

from evolution_mcp.backends.base import BackendError
from evolution_mcp.config import load_config
from evolution_mcp.service import MailService, PermissionDenied


@pytest.fixture
def svc(maildir_config):
    return MailService(load_config(maildir_config))


def test_list_and_prioritize(svc):
    msgs = svc.list_messages("local", "Inbox", limit=10)
    assert len(msgs) == 4
    result = svc.prioritize("local", "Inbox", unread_only=False, since_days=None)
    top = result["messages"][0]
    assert top["subject"].startswith("URGENT")
    assert top["priority"]["bucket"] == "high"
    assert result["counts"]["low"] >= 1


def test_selected_mailboxes_enforced(svc):
    with pytest.raises(PermissionDenied):
        svc.list_messages("local", "Archive")
    msgs = svc.list_messages("local", "Inbox")
    with pytest.raises(PermissionDenied):
        svc.move_messages("local", "Inbox", [msgs[0]["uid"]], "Trash")


def test_rules_dry_run_then_apply(svc, maildir_root):
    plan = svc.apply_rules("local", "Inbox")
    assert plan["dry_run"] and plan["matched"] == 1
    assert plan["planned"][0]["move_to"] == "Newsletters"
    assert len(svc.list_messages("local", "Inbox")) == 4  # nothing moved yet
    svc.apply_rules("local", "Inbox", dry_run=False)
    assert len(svc.list_messages("local", "Inbox")) == 3
    news = mailbox.Maildir(str(maildir_root)).get_folder("Newsletters")
    assert len(news) == 1


def test_set_priority_flags_only_on_maildir(svc):
    uid = svc.list_messages("local", "Inbox", query="URGENT")[0]["uid"]
    res = svc.set_priority("local", "Inbox", [uid], "high")
    assert res["added"] == ["\\Flagged"]
    assert svc.get_message("local", "Inbox", uid)["flags"] == ["\\Flagged"]
    with pytest.raises(BackendError):
        svc.set_labels("local", "Inbox", [uid], add=["important"])


def test_reply_draft(svc, maildir_root):
    uid = svc.list_messages("local", "Inbox", query="Lunch")[0]["uid"]
    res = svc.create_draft("local", body="Yes, Friday works!", reply_to_uid=uid, reply_mailbox="Inbox")
    assert res["subject"] == "Re: Lunch on Friday?"
    drafts = mailbox.Maildir(str(maildir_root)).get_folder("Drafts")
    (msg,) = list(drafts)
    assert "D" in msg.get_flags() and "S" in msg.get_flags()
    assert msg["To"] == "Anna <anna@friends.example>"


def test_new_draft_needs_recipient(svc):
    with pytest.raises(ValueError):
        svc.create_draft("local", body="hi", subject="x")

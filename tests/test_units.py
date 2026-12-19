from __future__ import annotations

import textwrap
from datetime import datetime, timedelta, timezone

import pytest

from evolution_mcp import imap_utf7
from evolution_mcp.backends.imap import parse_fetch_response, parse_list_response, quote_mailbox
from evolution_mcp.config import ConfigError, PriorityConfig, Rule, label_keyword, load_config
from evolution_mcp.evolution_sources import discover_accounts, parse_folder_uri
from evolution_mcp.mail import build_draft, parse_bytes, summarize
from evolution_mcp.priority import score_message
from evolution_mcp.rules import first_match

from .conftest import make_message


@pytest.mark.parametrize("text, encoded", [
    ("INBOX", "INBOX"),
    ("Återkoppling", "&AMU-terkoppling"),
    ("Tom & Jerry", "Tom &- Jerry"),
    ("日本語", "&ZeVnLIqe-"),
])
def test_utf7_roundtrip(text, encoded):
    assert imap_utf7.encode(text) == encoded
    assert imap_utf7.decode(encoded) == text


def test_label_keywords():
    assert label_keyword("important") == "$Labelimportant"
    assert label_keyword("To Do".replace(" ", "")) == "$Labeltodo"
    assert label_keyword("$Custom") == "$Custom"
    # Custom labels follow Evolution's tag_from_name(): lower-case, specials -> "_", UTF-7
    assert label_keyword("Kund (VIP)") == "kund__vip_"
    assert label_keyword("Följ upp") == "f&APY-lj_upp"


def test_quote_mailbox():
    assert quote_mailbox('My "Box"') == '"My \\"Box\\""'
    assert quote_mailbox("Återkoppling") == '"&AMU-terkoppling"'


def test_parse_list_response():
    data = [b'(\\HasNoChildren \\Drafts) "/" Drafts', b'(\\HasNoChildren) "/" INBOX',
            b'(\\Noselect \\HasChildren) "/" "Work"', b'(\\HasNoChildren) "/" "&AMU-terkoppling"']
    names = dict(parse_list_response(data))
    assert set(names) == {"Drafts", "INBOX", "Work", "Återkoppling"}
    assert "\\Noselect" in names["Work"]


def test_parse_fetch_response():
    data = [
        (b'1 (UID 7 FLAGS (\\Seen $Labelimportant) RFC822.SIZE 120 INTERNALDATE "19-Dec-2026 10:00:00 +0100" BODY[]<0> {5}', b"hello"),
        b")",
        (b'2 (UID 9 BODY[]<0> {3}', b"abc"),
        b' FLAGS ())',
    ]
    recs = parse_fetch_response(data)
    assert [r["uid"] for r in recs] == ["7", "9"]
    assert recs[0]["flags"] == {"\\Seen", "$Labelimportant"}
    assert recs[0]["size"] == 120
    assert recs[0]["internal_date"].year == 2026
    assert recs[1]["body"] == b"abc"
    assert recs[1]["flags"] == set()


def test_discover_evolution_sources(tmp_path):
    src = tmp_path / "sources"
    src.mkdir()
    (src / "acct1.source").write_text(textwrap.dedent("""
        [Data Source]
        DisplayName=Work mail
        Enabled=true
        Parent=

        [Mail Account]
        BackendName=imapx
        IdentityUid=ident1

        [Authentication]
        Host=imap.example.com
        Port=993
        User=me@example.com
        Method=PLAIN

        [Security]
        Method=ssl-on-alternate-port
    """))
    (src / "ident1.source").write_text(textwrap.dedent("""
        [Data Source]
        DisplayName=me@example.com
        Parent=acct1

        [Mail Identity]
        Address=me@example.com
        Name=Me Myself

        [Mail Composition]
        DraftsFolder=folder://acct1/INBOX%2FDrafts
    """))
    (src / "addressbook.source").write_text("[Data Source]\nDisplayName=Contacts\n[Address Book]\nBackendName=local\n")
    accts = discover_accounts(tmp_path)
    assert len(accts) == 1
    a = accts[0]
    assert (a.host, a.port, a.user, a.security) == ("imap.example.com", 993, "me@example.com", "ssl-on-alternate-port")
    assert (a.address, a.full_name, a.drafts_folder) == ("me@example.com", "Me Myself", "INBOX/Drafts")

    cfg = tmp_path / "c.toml"
    cfg.write_text(textwrap.dedent(f"""
        [general]
        evolution_config_dir = "{tmp_path}"
        [[accounts]]
        name = "work"
        evolution_uid = "acct1"
        mailboxes = ["INBOX"]
    """))
    loaded = load_config(cfg).account("work")
    assert loaded.type == "imap"
    assert loaded.security == "ssl" and loaded.port == 993
    assert loaded.drafts_folder == "INBOX/Drafts"
    assert loaded.identity_uid == "ident1"


def test_parse_folder_uri():
    assert parse_folder_uri("folder://abc/Drafts", "abc") == "Drafts"
    assert parse_folder_uri("folder://other/Drafts", "abc") is None
    assert parse_folder_uri(None, "abc") is None


def test_config_requires_mailboxes(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[[accounts]]\nname = "x"\ntype = "maildir"\npath = "/tmp"\n')
    with pytest.raises(ConfigError, match="mailboxes"):
        load_config(cfg)


def test_config_rejects_rule_without_conditions(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[[rules]]\nname = "all"\nmove_to = "Archive"\n')
    with pytest.raises(ConfigError, match="no conditions"):
        load_config(cfg)


def _summary(subject, sender, headers=None, to="me@example.com", flags=()):
    return summarize(make_message(subject, sender, to=to, headers=headers), uid="1", mailbox="INBOX",
                     flags=set(flags))


def test_priority_scoring():
    cfg = PriorityConfig(vip_senders=["boss@example.com"])
    urgent = score_message(_summary("URGENT: sign today", "Boss <boss@example.com>"), cfg, ["me@example.com"])
    news = score_message(_summary("Weekly newsletter", "news@shop.example", {"List-Id": "<x>"}), cfg,
                         ["me@example.com"])
    normal = score_message(_summary("Lunch?", "anna@friends.example"), cfg, ["me@example.com"])
    assert urgent.bucket == "high" and any("VIP" in r for r in urgent.reasons)
    assert news.bucket == "low"
    assert normal.bucket == "normal"
    assert urgent.score > normal.score > news.score


def test_old_messages_score_lower():
    cfg = PriorityConfig()
    s = _summary("Hello", "anna@friends.example")
    fresh = score_message(s, cfg, [], now=s.date)
    old = score_message(s, cfg, [], now=s.date + timedelta(days=30))
    assert old.score < fresh.score


def test_rules_first_match():
    rules = [Rule(name="news", is_mailing_list=True, move_to="Newsletters"),
             Rule(name="boss", from_contains=["boss@"], add_labels=["important"])]
    news = _summary("Weekly", "news@shop.example", {"List-Id": "<x>"})
    boss = _summary("Hi", "boss@example.com")
    other = _summary("Hi", "x@y.example")
    assert first_match(rules, news, account="a").name == "news"
    assert first_match(rules, boss, account="a").name == "boss"
    assert first_match(rules, other, account="a") is None


def test_build_reply_draft():
    orig = parse_bytes(make_message("Project status", "Anna <anna@ex.org>", to="me@example.com, bob@ex.org",
                                    body="Where are we?\nThanks"))
    draft = build_draft(from_address="me@example.com", from_name="Me", to=[], subject="", body="All good.",
                        identity_uid="ident1", reply_to_message=orig, reply_all=True)
    assert draft["To"] == "Anna <anna@ex.org>"
    assert draft["Cc"] == "bob@ex.org"
    assert draft["Subject"] == "Re: Project status"
    assert draft["In-Reply-To"] == orig["Message-ID"]
    assert draft["X-Evolution-Identity"] == "ident1"
    text = draft.get_content()
    assert text.startswith("All good.") and "> Where are we?" in text


def test_html_only_body_snippet():
    raw = make_message("Hi", "a@b.example", body="", html="<p>Hello <b>there</b></p><style>x{}</style>")
    s = summarize(raw, uid="1", mailbox="INBOX", flags=set())
    assert "Hello" in s.snippet


def test_unknown_evolution_uid_lists_accounts(tmp_path, capsys):
    from evolution_mcp.__main__ import main

    src = tmp_path / "sources"
    src.mkdir()
    (src / "real-uid.source").write_text(
        "[Data Source]\nDisplayName=Jobb\n[Mail Account]\nBackendName=imapx\n"
        "[Authentication]\nHost=imap.example.se\nUser=petter\n")
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'[general]\nevolution_config_dir = "{tmp_path}"\n'
                   '[[accounts]]\nname = "pocdev"\nevolution_uid = "<uid>"\nmailboxes = ["INBOX"]\n')
    with pytest.raises(SystemExit) as exc:
        main(["check", "--config", str(cfg)])
    msg = str(exc.value)
    assert msg.startswith("Config error:") and "real-uid" in msg and "Jobb" in msg


def test_invalid_toml_is_config_error(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text("[[accounts]\nname=")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(cfg)


def test_flatpak_install_is_found(tmp_path, monkeypatch):
    from evolution_mcp import evolution_sources as es

    base = tmp_path / ".var" / "app" / "org.gnome.Evolution"
    src = base / "config" / "evolution" / "sources"
    src.mkdir(parents=True)
    (src / "f1.source").write_text("[Data Source]\nDisplayName=pocdev\n[Mail Account]\nBackendName=imapx\n"
                                   "[Authentication]\nHost=imap.example.se\nUser=p\n")
    monkeypatch.setattr(es, "NATIVE_CONFIG_DIR", tmp_path / "nope" / "evolution")
    monkeypatch.setattr(es, "FLATPAK_BASE", base)
    monkeypatch.setattr(es, "FLATPAK_CONFIG_DIR", base / "config" / "evolution")
    monkeypatch.setattr(es, "FLATPAK_DATA_DIR", base / "data" / "evolution")
    dirs = es.find_evolution_dirs()
    assert dirs.flatpak and dirs.config_dir == base / "config" / "evolution"
    assert dirs.data_dir == base / "data" / "evolution"
    assert [a.uid for a in es.discover_accounts()] == ["f1"]

    cfg = tmp_path / "c.toml"
    cfg.write_text('[[accounts]]\nname = "pocdev"\nevolution_uid = "f1"\nmailboxes = ["INBOX"]\n'
                   '[[accounts]]\nname = "local"\nevolution_uid = "local"\nmailboxes = ["Inbox"]\n')
    c = load_config(cfg)
    assert c.account("pocdev").evolution_flatpak is True
    assert c.account("local").path == base / "data" / "evolution" / "mail" / "local"


def test_flatpak_password_fallback(monkeypatch):
    from evolution_mcp import credentials

    calls = []

    def fake_lookup(cmd, uid):
        calls.append(cmd)
        return "pw" if cmd[0] == "flatpak" else None

    monkeypatch.setattr(credentials, "_secret_tool_lookup", fake_lookup)
    monkeypatch.setattr(credentials.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert credentials.lookup_evolution_password("u1", flatpak=True) == "pw"
    assert calls[1] == ["flatpak", "run", "--command=secret-tool", "org.gnome.Evolution"]
    calls.clear()
    assert credentials.lookup_evolution_password("u1", flatpak=False) is None
    assert len(calls) == 1

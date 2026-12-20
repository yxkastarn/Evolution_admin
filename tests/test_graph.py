"""Microsoft Graph backend against a small in-memory fake of the Graph API."""

from __future__ import annotations

import base64
import json
import re
import textwrap
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from evolution_mcp.backends.graph import GraphBackend, category_to_keyword, keyword_to_category
from evolution_mcp.config import load_config
from evolution_mcp.msauth import MicrosoftAuth, TokenStore
from evolution_mcp.service import MailService


def _msg(mid, subject, sender, *, read=False, headers=None, folder="inbox-id", date="2026-12-19T10:00:00Z"):
    return {"id": mid, "folder": folder, "subject": subject,
            "from": {"emailAddress": {"name": sender.split("@")[0], "address": sender}},
            "toRecipients": [{"emailAddress": {"name": "Petter", "address": "me@pocdev.example"}}],
            "ccRecipients": [], "receivedDateTime": date, "isRead": read,
            "flag": {"flagStatus": "notFlagged"}, "categories": [], "importance": "normal",
            "bodyPreview": f"Body of {subject}", "internetMessageId": f"<{mid}@x>",
            "internetMessageHeaders": [{"name": k, "value": v} for k, v in (headers or {}).items()]}


class FakeGraph(BaseHTTPRequestHandler):
    state: dict = {}

    def _send(self, code, payload=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self):  # noqa: N802
        assert self.headers["Authorization"] == "Bearer tok"
        url = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(url.query)
        st = self.state
        if url.path == "/v1.0/me/mailFolders":
            return self._send(200, {"value": [
                {"id": "inbox-id", "displayName": "Inkorg", "childFolderCount": 1},
                {"id": "archive-id", "displayName": "Arkiv", "childFolderCount": 0},
                {"id": "drafts-id", "displayName": "Utkast", "childFolderCount": 0}]})
        if url.path == "/v1.0/me/mailFolders/inbox-id/childFolders":
            return self._send(200, {"value": [{"id": "proj-id", "displayName": "Projekt", "childFolderCount": 0}]})
        m = re.match(r"^/v1.0/me/mailFolders/([^/]+)/messages$", url.path)
        if m:
            fid = {"inbox": "inbox-id", "archive": "archive-id", "drafts": "drafts-id"}.get(m.group(1), m.group(1))
            st["last_filter"] = q.get("$filter", [""])[0]
            items = [x for x in st["messages"].values() if x["folder"] == fid]
            if "isRead eq false" in st["last_filter"]:
                items = [x for x in items if not x["isRead"]]
            items.sort(key=lambda x: x["receivedDateTime"], reverse=True)
            return self._send(200, {"value": items[: int(q.get("$top", ["50"])[0])]})
        m = re.match(r"^/v1.0/me/messages/([^/]+)(/\$value)?$", url.path)
        if m:
            msg = st["messages"][urllib.parse.unquote(m.group(1))]
            if m.group(2):
                raw = (f"From: {msg['from']['emailAddress']['address']}\r\nTo: me@pocdev.example\r\n"
                       f"Subject: {msg['subject']}\r\nMessage-ID: {msg['internetMessageId']}\r\n\r\n"
                       f"{msg['bodyPreview']}\r\n").encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                return self.wfile.write(raw)
            return self._send(200, msg)
        self._send(404, {"error": {"message": "nope"}})

    def do_PATCH(self):  # noqa: N802
        mid = urllib.parse.unquote(self.path.split("/")[-1])
        self.state["messages"][mid].update(json.loads(self._body()))
        self._send(200, self.state["messages"][mid])

    def do_POST(self):  # noqa: N802
        st = self.state
        if self.path == "/v1.0/me/messages":
            assert self.headers["Content-Type"] == "text/plain"
            st["drafts"].append(base64.b64decode(self._body()))
            return self._send(201, {"id": f"draft{len(st['drafts'])}"})
        m = re.match(r"^/v1.0/me/messages/([^/]+)/move$", self.path)
        if m:
            dest = json.loads(self._body())["destinationId"]
            mid = urllib.parse.unquote(m.group(1))
            if mid.startswith("draft"):
                st["draft_moves"].append(dest)
            else:
                st["messages"][mid]["folder"] = {"archive": "archive-id"}.get(dest, dest)
            return self._send(201, {"id": mid})
        self._send(404, {"error": {"message": "nope"}})

    def log_message(self, *args):
        pass


@pytest.fixture
def graph(tmp_path):
    FakeGraph.state = {"messages": {
        "AAMk=1": _msg("AAMk=1", "Brådskande: avtal", "vd@pocdev.example"),
        "AAMk=2": _msg("AAMk=2", "Nyhetsbrev vecka 51", "news@shop.example",
                       headers={"List-Unsubscribe": "<mailto:x@shop.example>"}),
        "AAMk=3": _msg("AAMk=3", "Lunch?", "anna@friends.example", read=True),
    }, "drafts": [], "draft_moves": []}
    srv = HTTPServer(("127.0.0.1", 0), FakeGraph)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1.0"
    srv.shutdown()


def test_category_mapping():
    assert keyword_to_category("$Labelimportant") == "Important"
    assert keyword_to_category("$Labeltodo") == "To Do"
    assert category_to_keyword("Important") == "$Labelimportant"
    assert category_to_keyword("To Do") == "$Labeltodo"


def test_graph_backend_basics(graph):
    be = GraphBackend(lambda: "tok", base_url=graph)
    assert {"Inkorg", "Inkorg/Projekt", "Arkiv", "INBOX"} <= set(be.list_mailboxes())
    msgs = be.fetch_summaries("INBOX", unread_only=True, limit=10)
    assert [m.subject for m in msgs] == ["Brådskande: avtal", "Nyhetsbrev vecka 51"]
    assert FakeGraph.state["last_filter"].startswith("receivedDateTime ge ")
    assert msgs[1].is_mailing_list
    be.add_flags("INBOX", ["AAMk=1"], ["$Labelimportant", "\\Flagged"])
    stored = FakeGraph.state["messages"]["AAMk=1"]
    assert stored["categories"] == ["Important"] and stored["flag"]["flagStatus"] == "flagged"
    be.remove_flags("INBOX", ["AAMk=1"], ["$Labelimportant"])
    assert stored["categories"] == []
    be.move("INBOX", ["AAMk=2"], "Arkiv")
    assert FakeGraph.state["messages"]["AAMk=2"]["folder"] == "archive-id"


def test_service_with_graph(graph, tmp_path, monkeypatch):
    cfg = tmp_path / "c.toml"
    cfg.write_text(textwrap.dedent(f"""
        [general]
        evolution_config_dir = "{tmp_path / 'noevo'}"
        [priority]
        vip_senders = ["vd@pocdev.example"]
        [[accounts]]
        name = "pocdev"
        type = "graph"
        client_id = "00000000-0000-0000-0000-000000000000"
        address = "me@pocdev.example"
        mailboxes = ["INBOX"]
        move_targets = ["Archive"]
    """))
    config = load_config(cfg)
    svc = MailService(config, backend_factory=lambda acct: GraphBackend(lambda: "tok", base_url=graph))
    result = svc.prioritize("pocdev", "INBOX", unread_only=False, since_days=None, apply=True)
    assert result["messages"][0]["subject"].startswith("Brådskande")
    assert result["counts"]["high"] == 1
    assert FakeGraph.state["messages"]["AAMk=1"]["categories"] == ["Important"]
    assert FakeGraph.state["messages"]["AAMk=2"]["categories"] == ["Later"]

    res = svc.create_draft("pocdev", body="Jag kommer!", reply_to_uid="AAMk=3", reply_mailbox="INBOX")
    assert res["subject"] == "Re: Lunch?"
    draft = FakeGraph.state["drafts"][0].decode()
    assert "In-Reply-To: <AAMk=3@x>" in draft and "Jag kommer!" in draft
    assert FakeGraph.state["draft_moves"] == []  # stays in Drafts

    svc.move_messages("pocdev", "INBOX", ["AAMk=2"], "Archive")
    assert FakeGraph.state["messages"]["AAMk=2"]["folder"] == "archive-id"


def test_token_refresh(tmp_path, monkeypatch):
    from evolution_mcp import msauth

    store = TokenStore("pocdev", tmp_path)
    store.save({"access_token": "old", "refresh_token": "r1", "expires_at": 0})
    assert oct((tmp_path / "pocdev.json").stat().st_mode & 0o777) == "0o600"
    calls = []

    def fake_post(url, data, timeout=30):
        calls.append((url, data))
        return {"access_token": "new", "expires_in": 3600}

    monkeypatch.setattr(msauth, "_post", fake_post)
    auth = MicrosoftAuth("pocdev", "cid", "contoso.example", store=store)
    assert auth.access_token() == "new"
    assert calls[0][0].endswith("/contoso.example/oauth2/v2.0/token")
    assert calls[0][1]["grant_type"] == "refresh_token"
    assert store.load()["refresh_token"] == "r1"  # kept when the server doesn't rotate it
    assert auth.access_token() == "new" and len(calls) == 1  # cached


def test_device_login(tmp_path, monkeypatch):
    from evolution_mcp import msauth

    responses = iter([
        {"device_code": "dc", "user_code": "ABCD", "verification_uri": "https://microsoft.com/devicelogin",
         "interval": 1, "expires_in": 60, "message": "Go to the page and enter ABCD"},
        {"error": "authorization_pending"},
        {"access_token": "tok", "refresh_token": "r", "expires_in": 3600},
    ])
    monkeypatch.setattr(msauth, "_post", lambda url, data, timeout=30: next(responses))
    shown = []
    auth = MicrosoftAuth("pocdev", "cid", store=TokenStore("pocdev", tmp_path))
    auth.device_login(show=shown.append, sleep=lambda s: None)
    assert shown == ["Go to the page and enter ABCD"]
    assert auth.access_token() == "tok"


def test_missing_client_id_message():
    from evolution_mcp.msauth import AuthError

    with pytest.raises(AuthError, match="client_id"):
        MicrosoftAuth("pocdev", "")


def test_discover_microsoft365(tmp_path):
    from evolution_mcp.__main__ import discover

    src = tmp_path / "sources"
    src.mkdir()
    (src / "m365.source").write_text(
        "[Data Source]\nDisplayName=petter@pocdev.example\n[Mail Account]\nBackendName=microsoft365\n"
        "[Microsoft365 Backend]\nOverrideOauth2=true\nOauth2ClientId=my-client\nOauth2Tenant=pocdev.example\n")
    out = discover(tmp_path)
    assert 'client_id = "my-client"' in out and "evolution-mcp login --account petter-pocdev-example" in out
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'[general]\nevolution_config_dir = "{tmp_path}"\n' + out.split("[priority]")[0].split("[agent]")[0]
                   + '[[accounts]]\nname = "p"\nevolution_uid = "m365"\nmailboxes = ["INBOX"]\n')
    acct = load_config(cfg).account("p")
    assert (acct.type, acct.client_id, acct.tenant) == ("graph", "my-client", "pocdev.example")


def test_tenant_defaults_to_mail_domain(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'[general]\nevolution_config_dir = "{tmp_path}"\n'
                   '[[accounts]]\nname = "a"\ntype = "graph"\nclient_id = "c"\naddress = "p@pocdev.example"\n'
                   'mailboxes = ["INBOX"]\n'
                   '[[accounts]]\nname = "b"\ntype = "graph"\nclient_id = "c"\ntenant = "t-id"\n'
                   'address = "p@pocdev.example"\nmailboxes = ["INBOX"]\n')
    c = load_config(cfg)
    assert c.account("a").tenant == "pocdev.example"
    assert c.account("b").tenant == "t-id"


def test_sign_in_error_hint(tmp_path, monkeypatch):
    from evolution_mcp import msauth

    monkeypatch.setattr(msauth, "_post", lambda url, data, timeout=30: {
        "error": "invalid_request", "error_description": "AADSTS50059: No tenant-identifying information found"})
    with pytest.raises(msauth.AuthError, match="set tenant"):
        MicrosoftAuth("a", "c", store=TokenStore("a", tmp_path)).device_login(show=lambda m: None)

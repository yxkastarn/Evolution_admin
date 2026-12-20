from __future__ import annotations

import json
import threading
import tomllib
import urllib.error
import urllib.request

import pytest

from evolution_mcp.admin import AdminApp, serve
from evolution_mcp.tomlwrite import dumps


def test_tomlwrite_roundtrip():
    data = {
        "agent": {"default": "local", "language": "svenska", "local": {"model": "m", "max_steps": 25}},
        "priority": {"vip_senders": ["a@b.se", "@c.se"], "high_threshold": 60, "flag_high": True},
        "accounts": [{"name": "x", "mailboxes": ["INBOX", "Inkorg/Ä \"q\""], "port": 993}],
        "rules": [{"name": "r", "is_mailing_list": True, "move_to": "Archive"}],
    }
    assert tomllib.loads(dumps(data)) == data


@pytest.fixture
def app(tmp_path):
    (tmp_path / "evo" / "sources").mkdir(parents=True)
    (tmp_path / "evo" / "sources" / "acc.source").write_text(
        "[Data Source]\nDisplayName=Jobb\n[Mail Account]\nBackendName=imapx\n"
        "[Authentication]\nHost=imap.example.se\nPort=993\nUser=p\n[Security]\nMethod=ssl-on-alternate-port\n")
    return AdminApp(tmp_path / "cfg" / "config.toml", state_dir=tmp_path / "state",
                    evolution_config_dir=tmp_path / "evo")


def test_state_and_save(app, tmp_path):
    st = app.state()
    assert not st["config_exists"] and st["config_errors"] == []
    assert [a["kind"] for a in st["evolution"]["accounts"]] == ["imap"]
    cfg = st["config"]
    cfg["general"] = {"evolution_config_dir": str(tmp_path / "evo")}
    cfg["accounts"] = [{"name": "jobb", "evolution_uid": "acc", "mailboxes": ["INBOX"], "host": "",
                        "port": "", "client_id": None}]
    assert app.save_raw(cfg) == []
    saved = tomllib.loads(app.config_path.read_text())
    assert saved["accounts"][0] == {"name": "jobb", "evolution_uid": "acc", "mailboxes": ["INBOX"]}
    # invalid config is refused and the file is left alone
    bad = dict(saved, rules=[{"name": "x", "move_to": "Archive"}])
    errors = app.save_raw(bad)
    assert errors and "no conditions" in errors[0]
    assert "rules" not in tomllib.loads(app.config_path.read_text())
    app.save_raw(saved)
    assert app.config_path.with_suffix(".toml.bak").exists()


def test_run_and_stop(app, tmp_path, monkeypatch):
    import subprocess
    import sys

    real_popen = subprocess.Popen
    monkeypatch.setattr("evolution_mcp.admin.subprocess.Popen",
                        lambda cmd, **kw: real_popen([sys.executable, "-c", "import time;print('hej',flush=True);time.sleep(30)"], **kw))
    assert app.start_run("jobb", "INBOX", "claude", None, False)["ok"]
    assert not app.start_run("jobb", "INBOX", "claude", None, False)["ok"]  # already running
    assert app.run_status("jobb")["running"]
    app.stop_run("jobb")
    app.runs["jobb"]["proc"].wait(5)
    assert not app.run_status("jobb")["running"]


def test_http_requires_token_and_local_host(app):
    server, url = serve(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = url.split("/?")[0]
    token = url.split("token=")[1]
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/api/state")
        assert exc.value.code == 403
        req = urllib.request.Request(base + "/api/state", headers={"X-Token": token})
        assert "evolution" in json.loads(urllib.request.urlopen(req).read())
        page = urllib.request.urlopen(url).read().decode()
        assert "Mejlassistent" in page and token in page
        # wrong Host header (DNS rebinding) is refused
        req = urllib.request.Request(base + "/api/state", headers={"X-Token": token, "Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(req)
        # POST needs JSON content type
        req = urllib.request.Request(base + "/api/stop", data=b"account=x", headers={"X-Token": token})
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(req)
    finally:
        server.shutdown()


def test_embedded_mode_prints_url_and_exits_when_stdin_closes(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    import evolution_mcp

    env = dict(os.environ, PYTHONPATH=str(Path(evolution_mcp.__file__).parent.parent))
    proc = subprocess.Popen(
        [sys.executable, "-m", "evolution_mcp", "--config", str(tmp_path / "c.toml"), "admin", "--embedded"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    try:
        line = proc.stdout.readline().strip()
        assert line.startswith("URL http://127.0.0.1:")
        url = line[4:]
        token = url.split("token=")[1]
        req = urllib.request.Request(url.split("?")[0] + "api/state", headers={"X-Token": token})
        assert "config_path" in json.load(urllib.request.urlopen(req, timeout=5))
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()

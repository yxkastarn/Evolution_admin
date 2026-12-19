from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from evolution_mcp.config import load_config
from evolution_mcp.tray import TrayController, desktop_entry


class FakeProc:
    def __init__(self, code=None):
        self.returncode = code

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(textwrap.dedent(f"""
        [agent]
        default = "claude"
        [tray]
        accounts = ["a"]
        interval_minutes = 10
        [[accounts]]
        name = "a"
        type = "maildir"
        path = "{tmp_path}"
        mailboxes = ["Inbox"]
    """))
    return load_config(p)


def _find(ctl, prefix):
    return next(i for i in ctl.items.values() if i.label.startswith(prefix))


def test_menu_and_actions(cfg, tmp_path):
    runs, notes = [], []

    def runner(cmd, out):
        runs.append(cmd)
        out.write_text("High: 1 message")
        return FakeProc()

    ctl = TrayController(cfg, None, state_dir=tmp_path / "state", runner=runner,
                         notify=lambda t, b: notes.append((t, b)))
    assert ctl.state.agent == "claude"
    ctl.activate(_find(ctl, "Codex").id)
    assert ctl.state.agent == "codex"
    ctl.activate(_find(ctl, "Tillåt ändringar").id)
    ctl.activate(_find(ctl, "Triage nu: a").id)
    cmd = runs[-1]
    assert cmd[cmd.index("--agent") + 1] == "codex" and "--allow-changes" in cmd
    assert ctl.icon_name == "mail-send-receive"
    assert not _find(ctl, "Triage nu: a").enabled  # disabled while running
    ctl.running.returncode = 0
    ctl.poll()
    assert ctl.state.last_status == "Klar: a"
    assert notes and notes[-1][0] == "Triage klar: a" and "High" in notes[-1][1]
    # state persists
    again = TrayController(cfg, None, state_dir=tmp_path / "state", runner=runner)
    assert again.state.agent == "codex" and again.state.allow_changes


def test_auto_runs_and_stop(cfg, tmp_path):
    runs = []
    ctl = TrayController(cfg, None, state_dir=tmp_path / "s", runner=lambda c, o: runs.append(c) or FakeProc())
    ctl.poll()
    assert runs == []  # automatic runs are off
    ctl.activate(_find(ctl, "Automatisk körning var 10").id)
    ctl.poll()
    assert len(runs) == 1
    ctl.activate(_find(ctl, "Stoppa pågående").id)
    ctl.poll()
    assert ctl.state.last_status == "Stoppad"
    ctl.poll()
    assert len(runs) == 1  # not due again yet


def test_desktop_entry():
    text = desktop_entry(autostart=True)
    assert f"Exec={sys.executable} -m evolution_mcp tray" in text and "X-GNOME-Autostart-enabled=true" in text


@pytest.mark.skipif(not shutil.which("dbus-daemon"), reason="dbus-daemon not installed")
def test_dbus_menu(cfg, tmp_path, monkeypatch):
    daemon = subprocess.Popen(["dbus-daemon", "--session", "--print-address=1", "--nofork"],
                              stdout=subprocess.PIPE, text=True)
    address = daemon.stdout.readline().strip()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    try:
        asyncio.run(_dbus_roundtrip(cfg, tmp_path))
    finally:
        daemon.terminate()


async def _dbus_roundtrip(cfg, tmp_path):
    from dbus_fast import Message, Variant
    from dbus_fast.aio import MessageBus

    from evolution_mcp.tray import run_tray

    holder = {}
    stop = asyncio.Event()

    def factory(**kw):
        holder["ctl"] = TrayController(cfg, None, state_dir=tmp_path / "d", runner=lambda c, o: FakeProc(), **kw)
        return holder["ctl"]

    task = asyncio.create_task(run_tray(factory, register=False, stop_event=stop))
    await asyncio.sleep(0.5)
    bus = await MessageBus().connect()
    name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
    reply = await bus.call(Message(destination=name, path="/MenuBar", interface="com.canonical.dbusmenu",
                                   member="GetLayout", signature="iias", body=[0, -1, []]))
    revision, (root_id, _props, children) = reply.body
    labels = [c.value[1].get("label").value for c in children if "label" in c.value[1]]
    assert any(l.startswith("Triage nu: a") for l in labels)
    agy_menu = next(c.value for c in children if c.value[1].get("label", Variant("s", "")).value.startswith("AI:"))
    codex_id = next(c.value[0] for c in agy_menu[2] if c.value[1]["label"].value == "Codex")
    await bus.call(Message(destination=name, path="/MenuBar", interface="com.canonical.dbusmenu", member="Event",
                           signature="isvu", body=[codex_id, "clicked", Variant("s", ""), 0]))
    assert holder["ctl"].state.agent == "codex"
    icon = await bus.call(Message(destination=name, path="/StatusNotifierItem",
                                  interface="org.freedesktop.DBus.Properties", member="Get", signature="ss",
                                  body=["org.kde.StatusNotifierItem", "IconName"]))
    assert icon.body[0].value == "mail-read"
    bus.disconnect()
    stop.set()
    assert await task == 0

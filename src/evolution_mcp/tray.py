"""System tray icon (StatusNotifierItem over D-Bus) to control the mail assistant.

Works on desktops that show StatusNotifierItem/AppIndicator icons: KDE Plasma,
GNOME with the "AppIndicator and KStatusNotifierItem Support" extension (on by
default in Ubuntu), XFCE, Cinnamon, MATE, Budgie. Pure Python (dbus-fast), so it
works with Flatpak Evolution and needs no GTK bindings.

Menu: run triage now, start/stop automatic runs, choose the AI, review-only
toggle, last result, settings, open Evolution, quit.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "evolution-mcp"
AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart" / "evolution-mcp-tray.desktop"
APPS_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"
AGENT_LABELS = {"local": "Lokal LLM", "claude": "Claude", "codex": "Codex", "agy": "Antigravity (agy)"}


# ---------------------------------------------------------------------------
# Controller: everything except D-Bus, so it can be tested on its own
# ---------------------------------------------------------------------------

@dataclass
class TrayState:
    agent: str = "local"
    allow_changes: bool = False
    auto: bool = False
    last_run: float | None = None
    last_status: str = "Inte körd än"

    @classmethod
    def load(cls, path: Path, default_agent: str) -> "TrayState":
        try:
            data = json.loads(path.read_text())
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return cls(agent=default_agent)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.__dict__))


@dataclass
class MenuItem:
    id: int
    label: str = ""
    action: object = None
    enabled: bool = True
    toggle: str | None = None  # "checkmark" | "radio"
    checked: bool = False
    separator: bool = False
    children: list["MenuItem"] = field(default_factory=list)

    def props(self) -> dict:
        if self.separator:
            return {"type": "separator"}
        p = {"label": self.label, "enabled": self.enabled, "visible": True}
        if self.toggle:
            p["toggle-type"] = self.toggle
            p["toggle-state"] = 1 if self.checked else 0
        if self.children:
            p["children-display"] = "submenu"
        return p


def _open(path_or_cmd: list[str] | Path) -> None:
    cmd = ["xdg-open", str(path_or_cmd)] if isinstance(path_or_cmd, Path) else path_or_cmd
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def evolution_command() -> list[str]:
    from .evolution_sources import FLATPAK_APP_ID, find_evolution_dirs

    if find_evolution_dirs().flatpak or not shutil.which("evolution"):
        return ["flatpak", "run", FLATPAK_APP_ID]
    return ["evolution"]


class TrayController:
    def __init__(self, config, config_path: str | None, *, notify=None, on_change=None,
                 state_dir: Path = STATE_DIR, runner=None):
        self.config = config
        self.config_path = config_path or str(config.path)
        self.tray_cfg = getattr(config, "tray", None) or {}
        self.accounts = self.tray_cfg.get("accounts") or list(config.accounts)
        self.mailbox = self.tray_cfg.get("mailbox", "INBOX")
        self.interval = max(5, int(self.tray_cfg.get("interval_minutes", 30))) * 60
        self.state_dir = state_dir
        self.state_file = state_dir / "tray.json"
        default_agent = config.agent.default if config.agent else "local"
        self.state = TrayState.load(self.state_file, default_agent)
        self.notify = notify or (lambda title, body: None)
        self.on_change = on_change or (lambda: None)
        self.runner = runner or self._run_subprocess
        self.running: subprocess.Popen | None = None
        self.quit_requested = False
        self._queue: list[str] = []
        self._current = ""
        self.revision = 1
        self.items: dict[int, MenuItem] = {}
        self.root = self.build_menu()

    # -- menu ------------------------------------------------------------------
    def build_menu(self) -> MenuItem:
        ids = iter(range(1, 1000))
        busy = self.running is not None and self.running.poll() is None

        def item(**kw) -> MenuItem:
            return MenuItem(id=next(ids), **kw)

        triage = [item(label=f"Triage nu: {a}", action=("run", a), enabled=not busy) for a in self.accounts]
        if busy:
            triage.append(item(label="Stoppa pågående körning", action=("stop_run",)))
        agents = item(label=f"AI: {AGENT_LABELS.get(self.state.agent, self.state.agent)}", children=[
            item(label=label, toggle="radio", checked=self.state.agent == key, action=("agent", key))
            for key, label in AGENT_LABELS.items()
        ])
        minutes = self.interval // 60
        children = [
            item(label=self.status_text(), enabled=False),
            item(separator=True),
            *triage,
            item(label=f"Automatisk körning var {minutes}:e minut", toggle="checkmark",
                 checked=self.state.auto, action=("auto",)),
            item(separator=True),
            agents,
            item(label="Tillåt ändringar (annars bara granskning och utkast)", toggle="checkmark",
                 checked=self.state.allow_changes, action=("allow_changes",)),
            item(separator=True),
            item(label="Visa senaste resultat", action=("open_result",)),
            item(label="Öppna adminfönster", action=("open_admin",)),
            item(label="Öppna inställningsfilen", action=("open_config",)),
            item(label="Öppna Evolution", action=("open_evolution",)),
            item(separator=True),
            item(label="Avsluta", action=("quit",)),
        ]
        root = MenuItem(id=0, children=children)
        self.items = {}

        def index(node: MenuItem) -> None:
            self.items[node.id] = node
            for child in node.children:
                index(child)

        index(root)
        return root

    def refresh(self) -> None:
        self.root = self.build_menu()
        self.revision += 1
        self.on_change()

    def status_text(self) -> str:
        if self.running is not None and self.running.poll() is None:
            return "Kör triage…"
        when = time.strftime("%H:%M", time.localtime(self.state.last_run)) if self.state.last_run else None
        auto = "automatik på" if self.state.auto else "automatik av"
        return f"{self.state.last_status}" + (f" ({when})" if when else "") + f", {auto}"

    @property
    def icon_name(self) -> str:
        if self.running is not None and self.running.poll() is None:
            return "mail-send-receive"
        return "mail-unread" if self.state.auto else "mail-read"

    # -- actions -----------------------------------------------------------------
    def activate(self, item_id: int) -> None:
        node = self.items.get(item_id)
        if not node or not node.action or not node.enabled:
            return
        kind, *args = node.action
        if kind == "run":
            self.start_run(args[0])
        elif kind == "stop_run":
            self.stop_run()
        elif kind == "auto":
            self.state.auto = not self.state.auto
        elif kind == "agent":
            self.state.agent = args[0]
        elif kind == "allow_changes":
            self.state.allow_changes = not self.state.allow_changes
        elif kind == "open_result":
            path = self.result_path(self.accounts[0]) if self.accounts else None
            if path and path.exists():
                _open(path)
            else:
                self.notify("Mejlassistent", "Inget resultat än. Kör en triage först.")
        elif kind == "open_admin":
            _open([sys.executable, "-m", "evolution_mcp", "admin", "--config", self.config_path])
        elif kind == "open_config":
            _open(Path(self.config_path))
        elif kind == "open_evolution":
            _open(evolution_command())
        elif kind == "quit":
            self.stop_run()
            self.quit_requested = True
        self.state.save(self.state_file)
        self.refresh()

    def result_path(self, account: str) -> Path:
        return self.state_dir / f"last-{account}.txt"

    def triage_command(self, account: str) -> list[str]:
        cmd = [sys.executable, "-m", "evolution_mcp", "triage", "--config", self.config_path,
               "--account", account, "--mailbox", self.mailbox, "--agent", self.state.agent]
        if self.state.allow_changes:
            cmd.append("--allow-changes")
        return cmd

    def _run_subprocess(self, cmd: list[str], out: Path) -> subprocess.Popen:
        out.parent.mkdir(parents=True, exist_ok=True)
        fh = out.open("w")
        return subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)

    def start_run(self, account: str) -> None:
        if self.running is not None and self.running.poll() is None:
            return
        self._current = account
        self.running = self.runner(self.triage_command(account), self.result_path(account))

    def stop_run(self) -> None:
        if self.running is not None and self.running.poll() is None:
            self.running.terminate()
            self.state.last_status = "Stoppad"
            self.state.last_run = time.time()

    def poll(self) -> None:
        """Call periodically: finishes runs and starts automatic ones."""
        if self.running is not None and self.running.poll() is not None:
            code = self.running.returncode
            account = self._current
            self.running = None
            self.state.last_run = time.time()
            if code == 0:
                self.state.last_status = f"Klar: {account}"
                text = ""
                try:
                    text = self.result_path(account).read_text()[-400:]
                except OSError:
                    pass
                self.notify(f"Triage klar: {account}", text.strip() or "Se senaste resultat.")
            elif self.state.last_status != "Stoppad":
                self.state.last_status = f"Fel ({code}): {account}"
                self.notify("Triage misslyckades", f"{account}: se senaste resultat.")
            self.state.save(self.state_file)
            self.refresh()
            if self._queue:
                self.start_run(self._queue.pop(0))
                self.refresh()
            return
        if self.state.auto and self.running is None and self.accounts:
            due = (self.state.last_run or 0) + self.interval
            if time.time() >= due:
                self._queue = list(self.accounts[1:])
                self.start_run(self.accounts[0])
                self.refresh()


# ---------------------------------------------------------------------------
# D-Bus: StatusNotifierItem + com.canonical.dbusmenu
# ---------------------------------------------------------------------------

def _dbus_classes():
    from dbus_fast import PropertyAccess, Variant
    from dbus_fast.service import ServiceInterface, dbus_property, method, signal

    def layout(node: MenuItem, depth: int):
        props = {k: Variant({bool: "b", int: "i", str: "s"}[type(v)], v) for k, v in node.props().items()}
        children = []
        if depth != 0:
            children = [Variant("(ia{sv}av)", layout(c, depth - 1)) for c in node.children]
        return [node.id, props, children]

    class DBusMenu(ServiceInterface):
        def __init__(self, ctl: TrayController):
            super().__init__("com.canonical.dbusmenu")
            self.ctl = ctl

        @method()
        def GetLayout(self, parent_id: "i", recursion_depth: "i", property_names: "as") -> "u(ia{sv}av)":
            node = self.ctl.items.get(parent_id, self.ctl.root)
            return [self.ctl.revision, layout(node, recursion_depth)]

        @method()
        def GetGroupProperties(self, ids: "ai", property_names: "as") -> "a(ia{sv})":
            out = []
            for i in ids or list(self.ctl.items):
                node = self.ctl.items.get(i)
                if node:
                    out.append([i, layout(node, 0)[1]])
            return out

        @method()
        def GetProperty(self, id: "i", name: "s") -> "v":
            node = self.ctl.items.get(id)
            value = node.props().get(name, "") if node else ""
            return Variant({bool: "b", int: "i", str: "s"}[type(value)], value)

        @method()
        def Event(self, id: "i", event_id: "s", data: "v", timestamp: "u"):
            if event_id == "clicked":
                self.ctl.activate(id)

        @method()
        def EventGroup(self, events: "a(isvu)") -> "ai":
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self.ctl.activate(item_id)
            return []

        @method()
        def AboutToShow(self, id: "i") -> "b":
            return False

        @method()
        def AboutToShowGroup(self, ids: "ai") -> "aiai":
            return [[], []]

        @signal()
        def LayoutUpdated(self) -> "ui":
            return [self.ctl.revision, 0]

        @dbus_property(access=PropertyAccess.READ)
        def Version(self) -> "u":
            return 3

        @dbus_property(access=PropertyAccess.READ)
        def TextDirection(self) -> "s":
            return "ltr"

        @dbus_property(access=PropertyAccess.READ)
        def Status(self) -> "s":
            return "normal"

        @dbus_property(access=PropertyAccess.READ)
        def IconThemePath(self) -> "as":
            return []

    class StatusNotifierItem(ServiceInterface):
        def __init__(self, ctl: TrayController):
            super().__init__("org.kde.StatusNotifierItem")
            self.ctl = ctl

        @dbus_property(access=PropertyAccess.READ)
        def Category(self) -> "s":
            return "ApplicationStatus"

        @dbus_property(access=PropertyAccess.READ)
        def Id(self) -> "s":
            return "evolution-mcp"

        @dbus_property(access=PropertyAccess.READ)
        def Title(self) -> "s":
            return "Mejlassistent"

        @dbus_property(access=PropertyAccess.READ)
        def Status(self) -> "s":
            return "Active"

        @dbus_property(access=PropertyAccess.READ)
        def WindowId(self) -> "i":
            return 0

        @dbus_property(access=PropertyAccess.READ)
        def IconName(self) -> "s":
            return self.ctl.icon_name

        @dbus_property(access=PropertyAccess.READ)
        def IconThemePath(self) -> "s":
            return ""

        @dbus_property(access=PropertyAccess.READ)
        def ToolTip(self) -> "(sa(iiay)ss)":
            return [self.ctl.icon_name, [], "Mejlassistent", self.ctl.status_text()]

        @dbus_property(access=PropertyAccess.READ)
        def ItemIsMenu(self) -> "b":
            return True

        @dbus_property(access=PropertyAccess.READ)
        def Menu(self) -> "o":
            return "/MenuBar"

        @method()
        def Activate(self, x: "i", y: "i"):
            pass

        @method()
        def SecondaryActivate(self, x: "i", y: "i"):
            pass

        @method()
        def ContextMenu(self, x: "i", y: "i"):
            pass

        @method()
        def Scroll(self, delta: "i", orientation: "s"):
            pass

        @signal()
        def NewIcon(self):
            pass

        @signal()
        def NewToolTip(self):
            pass

        @signal()
        def NewTitle(self):
            pass

    return DBusMenu, StatusNotifierItem


async def _notify(bus, title: str, body: str) -> None:
    from dbus_fast import Message, MessageType

    try:
        await bus.call(Message(
            destination="org.freedesktop.Notifications", path="/org/freedesktop/Notifications",
            interface="org.freedesktop.Notifications", member="Notify", signature="susssasa{sv}i",
            body=["Mejlassistent", 0, "mail-unread", title, body, [], {}, -1]))
    except Exception:
        pass


async def run_tray(controller_factory, register: bool = True, stop_event: asyncio.Event | None = None):
    from dbus_fast import Message, MessageType
    from dbus_fast.aio import MessageBus

    bus = await MessageBus().connect()
    DBusMenu, StatusNotifierItem = _dbus_classes()
    loop = asyncio.get_running_loop()
    holder = {}

    def changed():
        if "menu" in holder:
            holder["menu"].LayoutUpdated()
            holder["sni"].NewIcon()
            holder["sni"].NewToolTip()

    def notify(title, body):
        loop.create_task(_notify(bus, title, body))

    ctl = controller_factory(notify=notify, on_change=changed)
    holder["menu"] = DBusMenu(ctl)
    holder["sni"] = StatusNotifierItem(ctl)
    bus.export("/MenuBar", holder["menu"])
    bus.export("/StatusNotifierItem", holder["sni"])
    name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
    await bus.request_name(name)
    if register:
        reply = await bus.call(Message(
            destination="org.kde.StatusNotifierWatcher", path="/StatusNotifierWatcher",
            interface="org.kde.StatusNotifierWatcher", member="RegisterStatusNotifierItem",
            signature="s", body=[name]))
        if reply.message_type == MessageType.ERROR:
            print("No system tray (StatusNotifierWatcher) found on this desktop. On GNOME, enable the "
                  "'AppIndicator and KStatusNotifierItem Support' extension.", file=sys.stderr)
            bus.disconnect()
            return 1
    stop_event = stop_event or asyncio.Event()
    while not ctl.quit_requested and not stop_event.is_set():
        ctl.poll()
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=2)
        except asyncio.TimeoutError:
            pass
    bus.disconnect()
    return 0


def desktop_entry(autostart: bool) -> str:
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Mejlassistent (Evolution)",
        "Comment=Prioritera, sortera och skriv utkast i Evolution med AI",
        f"Exec={sys.executable} -m evolution_mcp tray",
        "Icon=mail-unread",
        "Terminal=false",
        "Categories=Network;Email;",
    ]
    if autostart:
        lines.append("X-GNOME-Autostart-enabled=true")
    return "\n".join(lines) + "\n"


def install_desktop_files() -> list[Path]:
    written = []
    for path, autostart in ((APPS_DIR / "evolution-mcp-tray.desktop", False), (AUTOSTART, True)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(desktop_entry(autostart))
        written.append(path)
    return written


def main(config_path: str | None, install: bool = False) -> int:
    from .config import load_config

    if install:
        for p in install_desktop_files():
            print(f"Wrote {p}")
        return 0
    cfg = load_config(config_path)
    factory = lambda **kw: TrayController(cfg, config_path, **kw)  # noqa: E731
    return asyncio.run(run_tray(factory))

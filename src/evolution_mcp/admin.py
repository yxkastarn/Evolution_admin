"""Admin window: a local web app for setting up and running the mail assistant.

``evolution-mcp admin`` starts a server on 127.0.0.1 (random port), protected by
a random token, and opens it in the browser (as an app window in Chromium-based
browsers when available). No extra Python packages or GUI toolkits are needed.
"""

from __future__ import annotations

import http.server
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.parse
import urllib.request
from importlib import resources
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, ConfigError, load_config
from .evolution_sources import discover_accounts, find_evolution_dirs
from .tomlwrite import dumps

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "evolution-mcp"
APPS_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"


def _evo_kind(backend: str) -> str | None:
    return {"imapx": "imap", "imap": "imap", "maildir": "maildir", "local": "maildir",
            "microsoft365": "graph"}.get(backend)


class AdminApp:
    """State and actions behind the admin window (no HTTP here, so it can be tested)."""

    def __init__(self, config_path: str | Path | None = None, state_dir: Path = STATE_DIR,
                 evolution_config_dir: Path | None = None):
        self.config_path = Path(config_path or os.environ.get("EVOLUTION_MCP_CONFIG") or DEFAULT_CONFIG_PATH)
        self.state_dir = state_dir
        self.evo_dir = evolution_config_dir
        self.runs: dict[str, dict] = {}
        self.logins: dict[str, dict] = {}
        self.lock = threading.Lock()

    # -- config file -------------------------------------------------------------
    def read_raw(self) -> dict:
        if not self.config_path.exists():
            return {"agent": {"default": "claude"}, "priority": {"vip_senders": []}, "accounts": []}
        with self.config_path.open("rb") as fh:
            return tomllib.load(fh)

    def validate(self, raw: dict) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(dumps(raw))
            try:
                load_config(path)
            except ConfigError as exc:
                return [str(exc)]
        return []

    def save_raw(self, raw: dict) -> list[str]:
        raw = _clean(raw)
        errors = self.validate(raw)
        if errors:
            return errors
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        if self.config_path.exists():
            shutil.copy2(self.config_path, self.config_path.with_suffix(".toml.bak"))
        self.config_path.write_text(dumps(raw))
        return []

    # -- overview ----------------------------------------------------------------
    def state(self) -> dict:
        dirs = find_evolution_dirs()
        evo_dir = self.evo_dir or dirs.config_dir
        evo = []
        for a in discover_accounts(evo_dir):
            evo.append({**a.as_dict(), "kind": _evo_kind(a.backend)})
        raw, error = {}, None
        try:
            raw = self.read_raw()
        except (OSError, tomllib.TOMLDecodeError) as exc:
            error = str(exc)
        errors = self.validate(raw) if raw and not error else ([error] if error else [])
        return {
            "config_path": str(self.config_path),
            "config_exists": self.config_path.exists(),
            "config": raw,
            "config_errors": errors,
            "evolution": {"dir": str(evo_dir), "flatpak": dirs.flatpak, "accounts": evo},
            "runs": {k: self.run_status(k) for k in self.runs},
            "logins": self.logins,
            "agents_available": {name: bool(shutil.which(name)) for name in ("claude", "codex", "agy")},
            "secret_tool": bool(shutil.which("secret-tool")),
        }

    # -- actions -----------------------------------------------------------------
    def check(self, account: str) -> dict:
        from .service import open_backend

        try:
            acct = load_config(self.config_path).account(account)
            be = open_backend(acct)
            try:
                folders = be.list_mailboxes()
            finally:
                be.close()
        except Exception as exc:  # shown to the user
            return {"ok": False, "error": str(exc)}
        lower = {f.lower() for f in folders}
        wanted = acct.mailboxes + acct.move_targets + [acct.drafts_folder]
        return {"ok": all(w.lower() in lower for w in wanted), "folders": folders,
                "missing": [w for w in wanted if w.lower() not in lower]}

    def store_password(self, account: str, password: str) -> dict:
        tool = shutil.which("secret-tool")
        if not tool:
            return {"ok": False, "error": "secret-tool saknas. Installera libsecret-tools (Debian/Ubuntu) "
                                          "eller libsecret (Fedora/Arch)."}
        key = f"evolution-mcp-{account}"
        res = subprocess.run([tool, "store", f"--label=evolution-mcp {account}", "service", "evolution-mcp",
                              "account", key], input=password, text=True, capture_output=True, timeout=30)
        if res.returncode != 0:
            return {"ok": False, "error": res.stderr.strip() or "secret-tool store misslyckades"}
        raw = self.read_raw()
        for a in raw.get("accounts", []):
            if a.get("name") == account:
                a["password_command"] = f"secret-tool lookup service evolution-mcp account {key}"
                a.pop("password_env", None)
        errors = self.save_raw(raw)
        return {"ok": not errors, "error": "; ".join(errors)}

    def start_login(self, account: str) -> dict:
        from .msauth import AuthError, MicrosoftAuth

        acct = load_config(self.config_path).account(account)
        entry = {"status": "starting", "message": ""}
        self.logins[account] = entry

        def show(msg):
            entry["message"] = msg
            entry["status"] = "waiting"

        def work():
            try:
                MicrosoftAuth(acct.name, acct.client_id or "", acct.tenant).device_login(show=show)
                entry["status"] = "done"
            except AuthError as exc:
                entry["status"] = "error"
                entry["message"] = str(exc)

        threading.Thread(target=work, daemon=True).start()
        for _ in range(50):
            if entry["status"] != "starting":
                break
            time.sleep(0.1)
        return entry

    @staticmethod
    def list_models(base_url: str) -> dict:
        try:
            with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=5) as resp:
                data = json.loads(resp.read())
            return {"ok": True, "models": sorted(m.get("id", "") for m in data.get("data", []))}
        except Exception as exc:
            return {"ok": False, "error": f"Kunde inte nå {base_url}: {exc}"}

    def output_path(self, account: str) -> Path:
        return self.state_dir / f"last-{account}.txt"

    def start_run(self, account: str, mailbox: str, agent: str, model: str | None, allow_changes: bool) -> dict:
        with self.lock:
            cur = self.runs.get(account)
            if cur and cur["proc"].poll() is None:
                return {"ok": False, "error": "En körning pågår redan"}
            cmd = [sys.executable, "-m", "evolution_mcp", "triage", "--config", str(self.config_path),
                   "--account", account, "--mailbox", mailbox, "--agent", agent]
            if model:
                cmd += ["--model", model]
            if allow_changes:
                cmd.append("--allow-changes")
            out = self.output_path(account)
            out.parent.mkdir(parents=True, exist_ok=True)
            fh = out.open("w")
            proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
            self.runs[account] = {"proc": proc, "started": time.time(), "agent": agent, "mailbox": mailbox}
        return {"ok": True}

    def stop_run(self, account: str) -> dict:
        cur = self.runs.get(account)
        if cur and cur["proc"].poll() is None:
            cur["proc"].terminate()
        return {"ok": True}

    def run_status(self, account: str) -> dict:
        cur = self.runs.get(account)
        out = self.output_path(account)
        text = out.read_text(errors="replace")[-20000:] if out.exists() else ""
        if not cur:
            return {"running": False, "code": None, "output": text}
        code = cur["proc"].poll()
        return {"running": code is None, "code": code, "output": text, "agent": cur["agent"],
                "mailbox": cur["mailbox"], "started": cur["started"]}


def _clean(raw: dict) -> dict:
    """Drop empty optional values (None, "") that the form sends."""
    if isinstance(raw, dict):
        out = {}
        for k, v in raw.items():
            if v is None or v == "":
                continue
            v = _clean(v)
            if isinstance(v, dict) and not v:
                continue
            out[k] = v
        return out
    if isinstance(raw, list):
        return [_clean(x) for x in raw]
    return raw


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def make_handler(app: AdminApp, token: str):
    page = resources.files("evolution_mcp").joinpath("static/admin.html").read_text(encoding="utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "evolution-mcp-admin"

        def log_message(self, *args):
            pass

        def _send(self, code: int, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (
                body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost"):
                return False
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            supplied = self.headers.get("X-Token") or (q.get("token") or [""])[0]
            return secrets.compare_digest(supplied, token)

        def do_GET(self):  # noqa: N802
            if not self._authorized():
                return self._send(403, {"error": "forbidden"})
            url = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(url.query)
            if url.path == "/":
                return self._send(200, page.replace("__TOKEN__", token), "text/html")
            if url.path == "/api/state":
                return self._send(200, app.state())
            if url.path == "/api/models":
                return self._send(200, app.list_models((q.get("base_url") or ["http://localhost:11434/v1"])[0]))
            if url.path == "/api/run":
                return self._send(200, app.run_status((q.get("account") or [""])[0]))
            return self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if not self._authorized() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self._send(403, {"error": "forbidden"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            path = urllib.parse.urlparse(self.path).path
            try:
                if path == "/api/config":
                    errors = app.save_raw(body.get("config", {}))
                    return self._send(200, {"ok": not errors, "errors": errors})
                if path == "/api/check":
                    return self._send(200, app.check(body["account"]))
                if path == "/api/password":
                    return self._send(200, app.store_password(body["account"], body["password"]))
                if path == "/api/login":
                    return self._send(200, app.start_login(body["account"]))
                if path == "/api/run":
                    return self._send(200, app.start_run(body["account"], body.get("mailbox") or "INBOX",
                                                         body["agent"], body.get("model"),
                                                         bool(body.get("allow_changes"))))
                if path == "/api/stop":
                    return self._send(200, app.stop_run(body["account"]))
            except (KeyError, ConfigError) as exc:
                return self._send(200, {"ok": False, "error": str(exc)})
            return self._send(404, {"error": "not found"})

    return Handler


def serve(app: AdminApp, port: int = 0) -> tuple[http.server.ThreadingHTTPServer, str]:
    token = secrets.token_urlsafe(24)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, token))
    url = f"http://127.0.0.1:{server.server_port}/?token={token}"
    return server, url


def open_window(url: str) -> None:
    for browser in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "brave-browser",
                    "microsoft-edge"):
        if shutil.which(browser):
            subprocess.Popen([browser, f"--app={url}", "--window-size=1100,800"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
    for opener in ("xdg-open", "gio"):
        if shutil.which(opener):
            args = [opener, url] if opener == "xdg-open" else [opener, "open", url]
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
    import webbrowser

    webbrowser.open(url)


def desktop_entry() -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=Mejlassistent",
        "Comment=Inställningar och körningar för AI-mejlassistenten i Evolution",
        f"Exec={sys.executable} -m evolution_mcp admin",
        "Icon=mail-unread",
        "Terminal=false",
        "Categories=Network;Email;Settings;",
    ]) + "\n"


def _shutdown_on_stdin_eof(server: http.server.ThreadingHTTPServer) -> None:
    """Embedded mode: the Evolution plugin holds our stdin open and closes it when Evolution exits."""
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except (OSError, ValueError):
        pass
    server.shutdown()


def main(config_path: str | None, install: bool = False, no_browser: bool = False, port: int = 0,
         embedded: bool = False) -> int:
    if install:
        path = APPS_DIR / "evolution-mcp-admin.desktop"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(desktop_entry())
        print(f"Wrote {path}. 'Mejlassistent' now appears in the app menu.")
        return 0
    app = AdminApp(config_path)
    server, url = serve(app, port)
    if embedded:
        # The Evolution plugin reads this line and shows the page in its own window.
        print(f"URL {url}", flush=True)
        threading.Thread(target=_shutdown_on_stdin_eof, args=(server,), daemon=True).start()
    else:
        print(f"Adminfönster: {url}\nStäng med Ctrl+C.", flush=True)
    if not no_browser and not embedded:
        open_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for account in list(app.runs):
            app.stop_run(account)
        server.server_close()
    return 0

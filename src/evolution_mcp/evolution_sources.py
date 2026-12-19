"""Read Evolution's account definitions.

Evolution (via evolution-data-server) stores every account as a GKeyFile in
``~/.config/evolution/sources/<uid>.source``. Relevant groups/keys:

* ``[Data Source]``     DisplayName, Enabled, Parent
* ``[Mail Account]``    BackendName (``imapx``, ``maildir``, ...), IdentityUid
* ``[Authentication]``  Host, Port, User, Method
* ``[Security]``        Method (``none``, ``ssl-on-alternate-port``,
                        ``starttls-on-standard-port``)
* ``[Mail Identity]``   Address, Name (on the identity source)
* ``[Mail Composition]`` DraftsFolder (``folder://<account-uid>/<folder>``)

Passwords are stored in the Secret Service (GNOME Keyring) with the
attribute ``e-source-uid=<uid>`` (schema ``org.gnome.Evolution.Data.Source``).
"""

from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

NATIVE_CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "evolution"
NATIVE_DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "evolution"

# Flatpak (Flathub) install: the sandbox maps XDG dirs to ~/.var/app/<app-id>/{config,data}.
FLATPAK_APP_ID = "org.gnome.Evolution"
FLATPAK_BASE = Path.home() / ".var" / "app" / FLATPAK_APP_ID
FLATPAK_CONFIG_DIR = FLATPAK_BASE / "config" / "evolution"
FLATPAK_DATA_DIR = FLATPAK_BASE / "data" / "evolution"


@dataclass
class EvolutionDirs:
    config_dir: Path
    data_dir: Path
    flatpak: bool


def find_evolution_dirs() -> EvolutionDirs:
    """Pick the Evolution install that has account files: native first, then Flatpak."""
    if (NATIVE_CONFIG_DIR / "sources").is_dir():
        return EvolutionDirs(NATIVE_CONFIG_DIR, NATIVE_DATA_DIR, False)
    if (FLATPAK_CONFIG_DIR / "sources").is_dir():
        return EvolutionDirs(FLATPAK_CONFIG_DIR, FLATPAK_DATA_DIR, True)
    return EvolutionDirs(NATIVE_CONFIG_DIR, NATIVE_DATA_DIR, False)


def is_flatpak_dir(config_dir: Path) -> bool:
    try:
        return config_dir.expanduser().resolve().is_relative_to(FLATPAK_BASE.resolve())
    except OSError:
        return False


# Kept for backwards compatibility; resolved at import time.
DEFAULT_CONFIG_DIR = find_evolution_dirs().config_dir
DEFAULT_DATA_DIR = find_evolution_dirs().data_dir


@dataclass
class EvolutionAccount:
    uid: str
    display_name: str
    backend: str
    enabled: bool = True
    host: str | None = None
    port: int | None = None
    user: str | None = None
    auth_method: str | None = None
    security: str | None = None
    identity_uid: str | None = None
    address: str | None = None
    full_name: str | None = None
    drafts_folder: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "uid": self.uid,
            "display_name": self.display_name,
            "backend": self.backend,
            "enabled": self.enabled,
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "auth_method": self.auth_method,
            "security": self.security,
            "identity_uid": self.identity_uid,
            "address": self.address,
            "full_name": self.full_name,
            "drafts_folder": self.drafts_folder,
        }


def _read_keyfile(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # keep key case
    parser.read(path, encoding="utf-8")
    return parser


def _get(parser: configparser.ConfigParser, group: str, key: str) -> str | None:
    if parser.has_option(group, key):
        value = parser.get(group, key).strip()
        return value or None
    return None


def parse_folder_uri(uri: str | None, account_uid: str) -> str | None:
    """Turn ``folder://<uid>/<name>`` into ``<name>`` when it belongs to the account."""
    if not uri or not uri.startswith("folder://"):
        return None
    rest = uri[len("folder://"):]
    uid, _, name = rest.partition("/")
    if unquote(uid) != account_uid or not name:
        return None
    return unquote(name)


def discover_accounts(config_dir: Path | None = None) -> list[EvolutionAccount]:
    """Return all mail accounts defined in Evolution."""
    sources_dir = (config_dir or find_evolution_dirs().config_dir) / "sources"
    if not sources_dir.is_dir():
        return []

    parsed: dict[str, configparser.ConfigParser] = {}
    for path in sorted(sources_dir.glob("*.source")):
        try:
            parsed[path.stem] = _read_keyfile(path)
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue

    accounts: list[EvolutionAccount] = []
    for uid, kf in parsed.items():
        if not kf.has_section("Mail Account"):
            continue
        backend = _get(kf, "Mail Account", "BackendName") or "unknown"
        if backend in ("none", "vfolder"):
            continue  # not a real mailbox store (e.g. Search Folders)
        port = _get(kf, "Authentication", "Port")
        acct = EvolutionAccount(
            uid=uid,
            display_name=_get(kf, "Data Source", "DisplayName") or uid,
            backend=backend,
            enabled=(_get(kf, "Data Source", "Enabled") or "true").lower() == "true",
            host=_get(kf, "Authentication", "Host"),
            port=int(port) if port and port.isdigit() and int(port) > 0 else None,
            user=_get(kf, "Authentication", "User"),
            auth_method=_get(kf, "Authentication", "Method"),
            security=_get(kf, "Security", "Method"),
            identity_uid=_get(kf, "Mail Account", "IdentityUid"),
        )
        if kf.has_section("Microsoft365 Backend"):
            acct.extra = {k: v for k, v in kf.items("Microsoft365 Backend")}
        ident = parsed.get(acct.identity_uid or "")
        if ident is not None:
            acct.address = _get(ident, "Mail Identity", "Address")
            acct.full_name = _get(ident, "Mail Identity", "Name")
            acct.drafts_folder = parse_folder_uri(
                _get(ident, "Mail Composition", "DraftsFolder"), uid
            )
        accounts.append(acct)
    return accounts


def find_account(uid: str, config_dir: Path | None = None) -> EvolutionAccount | None:
    for acct in discover_accounts(config_dir):
        if acct.uid == uid:
            return acct
    return None

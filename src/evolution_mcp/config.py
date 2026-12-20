"""Configuration loading (TOML)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from typing import TYPE_CHECKING

from .evolution_sources import find_account, find_evolution_dirs, is_flatpak_dir

if TYPE_CHECKING:
    from .agents import AgentSettings

DEFAULT_CONFIG_PATH = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "evolution-mcp" / "config.toml"
)

# Evolution's built-in labels are stored as IMAP keywords (see
# evolution/src/mail/e-mail-label-list-store.c).
EVOLUTION_LABELS = {
    "important": "$Labelimportant",
    "work": "$Labelwork",
    "personal": "$Labelpersonal",
    "todo": "$Labeltodo",
    "later": "$Labellater",
}


class ConfigError(ValueError):
    pass


@dataclass
class AccountConfig:
    name: str
    type: str  # "imap", "maildir" or "graph" (Microsoft 365)
    mailboxes: list[str]
    move_targets: list[str] = field(default_factory=list)
    drafts_folder: str = "Drafts"
    address: str | None = None
    full_name: str | None = None
    identity_uid: str | None = None
    # IMAP
    host: str | None = None
    port: int | None = None
    security: str = "ssl"  # ssl | starttls | none
    user: str | None = None
    password_command: str | None = None
    password_env: str | None = None
    evolution_uid: str | None = None
    evolution_flatpak: bool = False  # Evolution runs as a Flatpak (affects password lookup)
    # Maildir
    path: Path | None = None
    # Microsoft Graph (Microsoft 365)
    client_id: str | None = None
    tenant: str = "organizations"

    def allowed_targets(self) -> set[str]:
        return set(self.mailboxes) | set(self.move_targets)


@dataclass
class PriorityConfig:
    vip_senders: list[str] = field(default_factory=list)
    urgent_keywords: list[str] = field(
        default_factory=lambda: ["urgent", "asap", "deadline", "action required", "brådskande", "viktigt"]
    )
    low_keywords: list[str] = field(
        default_factory=lambda: ["newsletter", "unsubscribe", "nyhetsbrev", "webinar", "sale", "rea"]
    )
    high_threshold: int = 60
    low_threshold: int = 25
    high_labels: list[str] = field(default_factory=lambda: ["important"])
    low_labels: list[str] = field(default_factory=lambda: ["later"])
    flag_high: bool = True


@dataclass
class Rule:
    name: str
    move_to: str | None = None
    add_labels: list[str] = field(default_factory=list)
    mark_read: bool = False
    flag: bool = False
    account: str | None = None
    mailbox: str | None = None
    from_contains: list[str] = field(default_factory=list)
    to_contains: list[str] = field(default_factory=list)
    subject_contains: list[str] = field(default_factory=list)
    body_contains: list[str] = field(default_factory=list)
    is_mailing_list: bool | None = None
    priority: str | None = None  # high | normal | low


@dataclass
class Config:
    accounts: dict[str, AccountConfig]
    priority: PriorityConfig
    rules: list[Rule]
    snippet_bytes: int = 20000
    path: Path | None = None
    agent: "AgentSettings | None" = None
    tray: dict = field(default_factory=dict)

    def account(self, name: str) -> AccountConfig:
        try:
            return self.accounts[name]
        except KeyError:
            raise ConfigError(
                f"Unknown account '{name}'. Configured accounts: {', '.join(self.accounts) or 'none'}"
            ) from None


_SECURITY_MAP = {
    "ssl-on-alternate-port": "ssl",
    "starttls-on-standard-port": "starttls",
    "none": "none",
}


def _str_list(value, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ConfigError(f"{where} must be a string or list of strings")


def _account_from_dict(raw: dict, evolution_config_dir: Path, evolution_data_dir: Path) -> AccountConfig:
    name = raw.get("name")
    if not name:
        raise ConfigError("Every [[accounts]] entry needs a 'name'")
    mailboxes = _str_list(raw.get("mailboxes"), f"accounts.{name}.mailboxes")
    if not mailboxes:
        raise ConfigError(
            f"Account '{name}' must list the mailboxes the assistant may work in (mailboxes = [...])"
        )

    evo_uid = raw.get("evolution_uid")
    evo = find_account(evo_uid, evolution_config_dir) if evo_uid else None
    if evo_uid and evo is None and evo_uid != "local":
        from .evolution_sources import discover_accounts

        known = discover_accounts(evolution_config_dir)
        if known:
            listing = "\n".join(
                f"  {a.uid}   ({a.display_name}, {a.user or a.address or '-'}@{a.host or 'local'})" for a in known
            )
            hint = (f"Mail accounts found in {evolution_config_dir / 'sources'}:\n{listing}\n"
                    'Set evolution_uid to one of these uids, or "local" for On This Computer.')
        else:
            hint = (f"No Evolution mail accounts found in {evolution_config_dir / 'sources'}. "
                    "Set host/user/security for the account instead (see config.example.toml).")
        raise ConfigError(f"Account '{name}': no Evolution account with uid '{evo_uid}' found.\n{hint}")

    acct_type = raw.get("type")
    if not acct_type:
        if evo_uid == "local" or (evo and evo.backend in ("maildir", "local")):
            acct_type = "maildir"
        elif evo and evo.backend in ("imapx", "imap"):
            acct_type = "imap"
        elif evo and evo.backend == "microsoft365":
            acct_type = "graph"
        elif raw.get("path"):
            acct_type = "maildir"
        else:
            acct_type = "imap"
    if acct_type not in ("imap", "maildir", "graph"):
        raise ConfigError(f"Account '{name}': type must be 'imap', 'maildir' or 'graph'")

    security = raw.get("security") or (evo and _SECURITY_MAP.get(evo.security or "")) or "ssl"
    if security not in ("ssl", "starttls", "none"):
        raise ConfigError(f"Account '{name}': security must be ssl, starttls or none")

    path = raw.get("path")
    if acct_type == "maildir" and not path and evo_uid == "local":
        path = evolution_data_dir / "mail" / "local"
    if acct_type == "maildir" and not path:
        raise ConfigError(f"Account '{name}': maildir accounts need 'path'")

    port = raw.get("port") or (evo.port if evo else None)
    if acct_type == "imap" and not port:
        port = {"ssl": 993, "starttls": 143, "none": 143}[security]

    acct = AccountConfig(
        name=name,
        type=acct_type,
        mailboxes=mailboxes,
        move_targets=_str_list(raw.get("move_targets"), f"accounts.{name}.move_targets"),
        drafts_folder=raw.get("drafts_folder") or (evo and evo.drafts_folder) or "Drafts",
        address=raw.get("address") or (evo.address if evo else None) or raw.get("user"),
        full_name=raw.get("full_name") or (evo.full_name if evo else None),
        identity_uid=raw.get("identity_uid") or (evo.identity_uid if evo else None),
        host=raw.get("host") or (evo.host if evo else None),
        port=int(port) if port else None,
        security=security,
        user=raw.get("user") or (evo.user if evo else None),
        password_command=raw.get("password_command"),
        password_env=raw.get("password_env"),
        evolution_uid=evo_uid,
        evolution_flatpak=is_flatpak_dir(evolution_config_dir),
        path=Path(path).expanduser() if path else None,
    )
    if acct.type == "graph":
        m365 = evo.extra if evo else {}
        override = (m365.get("OverrideOauth2", "false").lower() == "true")
        acct.client_id = raw.get("client_id") or (m365.get("Oauth2ClientId") if override else None)
        acct.address = acct.address or m365.get("Email")
        # Single-tenant app registrations need a tenant-specific endpoint; the mail
        # domain works as tenant name for the organization's verified domains.
        domain = acct.address.rsplit("@", 1)[1] if acct.address and "@" in acct.address else None
        acct.tenant = (raw.get("tenant") or (m365.get("Oauth2Tenant") if override else None)
                       or domain or "organizations")
        if raw.get("drafts_folder") is None and not (evo and evo.drafts_folder):
            acct.drafts_folder = "Drafts"
        return acct
    if acct.type == "imap" and (not acct.host or not acct.user):
        raise ConfigError(f"Account '{name}': IMAP accounts need host and user (or evolution_uid)")
    return acct


def _rule_from_dict(raw: dict) -> Rule:
    name = raw.get("name") or "unnamed rule"
    labels = _str_list(raw.get("add_labels"), f"rules.{name}.add_labels")
    rule = Rule(
        name=name,
        move_to=raw.get("move_to"),
        add_labels=labels,
        mark_read=bool(raw.get("mark_read", False)),
        flag=bool(raw.get("flag", False)),
        account=raw.get("account"),
        mailbox=raw.get("mailbox"),
        from_contains=_str_list(raw.get("from_contains"), f"rules.{name}.from_contains"),
        to_contains=_str_list(raw.get("to_contains"), f"rules.{name}.to_contains"),
        subject_contains=_str_list(raw.get("subject_contains"), f"rules.{name}.subject_contains"),
        body_contains=_str_list(raw.get("body_contains"), f"rules.{name}.body_contains"),
        is_mailing_list=raw.get("is_mailing_list"),
        priority=raw.get("priority"),
    )
    if not (rule.move_to or rule.add_labels or rule.mark_read or rule.flag):
        raise ConfigError(f"Rule '{name}' has no action (move_to, add_labels, mark_read or flag)")
    if not (rule.from_contains or rule.to_contains or rule.subject_contains or rule.body_contains
            or rule.is_mailing_list is not None or rule.priority):
        raise ConfigError(f"Rule '{name}' has no conditions and would match every message")
    if rule.priority and rule.priority not in ("high", "normal", "low"):
        raise ConfigError(f"Rule '{name}': priority must be high, normal or low")
    return rule


def load_config(path: Path | str | None = None) -> Config:
    path = Path(path or os.environ.get("EVOLUTION_MCP_CONFIG") or DEFAULT_CONFIG_PATH).expanduser()
    if not path.is_file():
        raise ConfigError(
            f"Config file not found: {path}. Run 'evolution-mcp discover' to generate one."
        )
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc

    general = data.get("general", {})
    dirs = find_evolution_dirs()
    evo_cfg = Path(general.get("evolution_config_dir", dirs.config_dir)).expanduser()
    evo_data = Path(general.get("evolution_data_dir", dirs.data_dir)).expanduser()

    accounts: dict[str, AccountConfig] = {}
    for raw in data.get("accounts", []):
        acct = _account_from_dict(raw, evo_cfg, evo_data)
        if acct.name in accounts:
            raise ConfigError(f"Duplicate account name '{acct.name}'")
        accounts[acct.name] = acct

    pdata = data.get("priority", {})
    defaults = PriorityConfig()
    priority = PriorityConfig(
        vip_senders=_str_list(pdata.get("vip_senders"), "priority.vip_senders"),
        urgent_keywords=_str_list(pdata["urgent_keywords"], "priority.urgent_keywords")
        if "urgent_keywords" in pdata else defaults.urgent_keywords,
        low_keywords=_str_list(pdata["low_keywords"], "priority.low_keywords")
        if "low_keywords" in pdata else defaults.low_keywords,
        high_threshold=int(pdata.get("high_threshold", defaults.high_threshold)),
        low_threshold=int(pdata.get("low_threshold", defaults.low_threshold)),
        high_labels=_str_list(pdata["high_labels"], "priority.high_labels")
        if "high_labels" in pdata else defaults.high_labels,
        low_labels=_str_list(pdata["low_labels"], "priority.low_labels")
        if "low_labels" in pdata else defaults.low_labels,
        flag_high=bool(pdata.get("flag_high", defaults.flag_high)),
    )

    rules = [_rule_from_dict(r) for r in data.get("rules", [])]
    from .agents import parse_agent_settings

    try:
        agent = parse_agent_settings(data.get("agent", {}))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    tray = dict(data.get("tray", {}))
    unknown = [a for a in tray.get("accounts", []) if a not in accounts]
    if unknown:
        raise ConfigError(f"[tray] accounts not configured: {', '.join(unknown)}")
    return Config(
        tray=tray,
        agent=agent,
        accounts=accounts,
        priority=priority,
        rules=rules,
        snippet_bytes=int(general.get("snippet_bytes", 20000)),
        path=path,
    )


def label_keyword(label: str) -> str:
    """Map a label name to the IMAP keyword Evolution uses for it.

    Built-in labels use ``$Label<name>``. Custom labels created in Evolution
    get a tag derived from the name the same way Evolution does it
    (``mail_label_list_store_tag_from_name``): lower-cased, the characters
    `` ()/{%*<>\\"`` replaced by ``_``, then IMAP modified UTF-7 encoded.
    A value starting with ``$`` is passed through unchanged.
    """
    from .imap_utf7 import encode as utf7_encode

    key = label.strip()
    if key.lower() in EVOLUTION_LABELS:
        return EVOLUTION_LABELS[key.lower()]
    if key.startswith("$"):
        return key
    tag = key.lower()
    for ch in ' ()/{%*<>\\"':
        tag = tag.replace(ch, "_")
    return utf7_encode(tag)


def keyword_label(keyword: str) -> str:
    """Reverse of :func:`label_keyword` for display."""
    from .imap_utf7 import decode as utf7_decode

    for name, kw in EVOLUTION_LABELS.items():
        if kw.lower() == keyword.lower():
            return name
    return utf7_decode(keyword)

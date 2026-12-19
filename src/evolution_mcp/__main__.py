"""Command line entry point.

    evolution-mcp [serve] [--config PATH]   run the MCP server on stdio (default)
    evolution-mcp discover                  print a config skeleton from Evolution's accounts
    evolution-mcp check [--config PATH]     test login and list folders for each account
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH
from .evolution_sources import discover_accounts


def _toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def discover(config_dir: Path | None = None) -> str:
    accounts = discover_accounts(config_dir)
    lines = [
        "# evolution-mcp config, generated from Evolution's accounts.",
        f"# Save as {DEFAULT_CONFIG_PATH} and edit 'mailboxes' to the folders the assistant may use.",
        "",
        "[priority]",
        'vip_senders = []            # e.g. ["boss@example.com", "@bigcustomer.com"]',
        "",
    ]
    if not accounts:
        lines.append("# No Evolution mail accounts found in ~/.config/evolution/sources.")
    for acct in accounts:
        if acct.backend in ("imapx", "imap"):
            kind = "imap"
        elif acct.backend in ("maildir", "local"):
            kind = "maildir"
        else:
            lines += [f"# Skipped '{acct.display_name}' (backend '{acct.backend}' is not supported).", ""]
            continue
        name = "".join(ch if ch.isalnum() else "-" for ch in acct.display_name.lower()).strip("-") or acct.uid
        lines += [
            "[[accounts]]",
            f"name = {_toml_str(name)}",
            f"# {acct.display_name} ({acct.backend}, {acct.user or ''}@{acct.host or 'local'})",
            f"evolution_uid = {_toml_str(acct.uid)}",
            'mailboxes = ["INBOX"]' if kind == "imap" else 'mailboxes = ["Inbox"]',
            "move_targets = []           # folders messages may be moved to, e.g. [\"Archive\"]",
        ]
        if acct.auth_method and "oauth" in acct.auth_method.lower():
            lines.append("# This account signs in with OAuth2; set password_command with an app password.")
            lines.append('# password_command = "secret-tool lookup service evolution-mcp account work"')
        lines.append("")
    if not any(a.uid == "local" for a in accounts):
        lines += [
            "# Evolution's local folders ('On This Computer'):",
            "# [[accounts]]",
            '# name = "local"',
            '# evolution_uid = "local"',
            '# mailboxes = ["Inbox"]',
            "",
        ]
    return "\n".join(lines)


def check(config_path: str | None) -> int:
    from .config import load_config
    from .service import open_backend

    cfg = load_config(config_path)
    status = 0
    for acct in cfg.accounts.values():
        try:
            be = open_backend(acct)
            try:
                folders = be.list_mailboxes()
            finally:
                be.close()
        except Exception as exc:  # report and continue
            print(f"[FAIL] {acct.name}: {exc}")
            status = 1
            continue
        lower = {f.lower() for f in folders}
        print(f"[ OK ] {acct.name}: {len(folders)} folders")
        for mb in acct.mailboxes + acct.move_targets + [acct.drafts_folder]:
            mark = "found" if mb.lower() in lower else "MISSING"
            print(f"       {mb}: {mark}")
            if mark == "MISSING":
                status = 1
    return status


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="evolution-mcp", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "discover", "check"])
    parser.add_argument("--config", help=f"config file (default {DEFAULT_CONFIG_PATH})")
    parser.add_argument("--evolution-config-dir", help="Evolution config dir (default ~/.config/evolution)")
    args = parser.parse_args(argv)

    if args.command == "discover":
        print(discover(Path(args.evolution_config_dir).expanduser() if args.evolution_config_dir else None))
        return
    if args.command == "check":
        sys.exit(check(args.config))

    from .server import run

    run(args.config)


if __name__ == "__main__":
    main()

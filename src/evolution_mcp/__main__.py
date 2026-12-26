"""Command line entry point.

    evolution-mcp [serve] [--review-only]        run the MCP server on stdio (default)
    evolution-mcp discover                       print a config skeleton from Evolution's accounts
    evolution-mcp check                          test login and folders for each account
    evolution-mcp login --account NAME           sign in to a Microsoft 365 account (device code)
    evolution-mcp admin [--install]              admin window: accounts, AI, run/stop, results
    evolution-mcp tray [--install]               tray icon menu: run/stop triage, pick AI, settings
    evolution-mcp setup --agent claude|codex|agy register the MCP server in that AI client
    evolution-mcp triage --agent local|claude|codex|agy --account NAME [--mailbox INBOX]
                                                 let the chosen AI triage a mailbox

All commands take --config PATH (default ~/.config/evolution-mcp/config.toml).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, ConfigError
from .evolution_sources import discover_accounts


def _toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _default_agent() -> str:
    import shutil

    for name in ("claude", "codex", "agy"):
        if shutil.which(name):
            return name
    return "local"


def discover(config_dir: Path | None = None) -> str:
    from .evolution_sources import find_evolution_dirs, is_flatpak_dir

    config_dir = config_dir or find_evolution_dirs().config_dir
    accounts = discover_accounts(config_dir)
    kind_label = "Flatpak" if is_flatpak_dir(config_dir) else "native"
    lines = [
        "# evolution-mcp config, generated from Evolution's accounts.",
        f"# Evolution install: {kind_label} ({config_dir})",
        f"# Save as {DEFAULT_CONFIG_PATH} and edit 'mailboxes' to the folders the assistant may use.",
        "",
        "[agent]",
        f'default = "{_default_agent()}"           # local | claude | codex | agy',
        '# language = "svenska"',
        "",
        "[agent.local]               # any OpenAI-compatible API with tool calling",
        'base_url = "http://localhost:11434/v1"   # Ollama; LM Studio: http://localhost:1234/v1',
        'model = ""                  # e.g. a tool-calling model you have pulled',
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
        elif acct.backend == "microsoft365":
            kind = "graph"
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
        ] if kind != "graph" else [
            "[[accounts]]",
            f"name = {_toml_str(name)}",
            f"# {acct.display_name} (Microsoft 365)",
            f"evolution_uid = {_toml_str(acct.uid)}",
            'mailboxes = ["INBOX"]',
            'move_targets = ["Archive"]',
        ]
        if kind == "graph":
            m365 = acct.extra or {}
            client = m365.get("Oauth2ClientId", "") if m365.get("OverrideOauth2", "").lower() == "true" else ""
            lines += [
                "# Microsoft 365 via Microsoft Graph. Needs your own app registration (see README),",
                "# then sign in once with: evolution-mcp login --account " + name,
                f"client_id = {_toml_str(client)}",
                '# tenant = "organizations"   # or your tenant id / domain',
            ]
        elif acct.auth_method and "oauth" in acct.auth_method.lower():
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


def _agent_choice(args, cfg) -> str:
    from .agents import AGENTS

    agent = args.agent or (cfg.agent.default if cfg and cfg.agent else "local")
    if agent not in AGENTS:
        sys.exit(f"Unknown agent '{agent}'. Choose one of: {', '.join(AGENTS)}")
    return agent


def triage(args) -> int:
    from .agents import AgentError, run_cli_agent, run_local_agent
    from .config import load_config
    from .server import triage_prompt

    cfg = load_config(args.config)
    agent = _agent_choice(args, cfg)
    if args.account not in cfg.accounts:
        sys.exit(f"Unknown account '{args.account}'. Configured: {', '.join(cfg.accounts)}")
    review_only = not args.allow_changes
    opts = cfg.agent.get(agent) if cfg.agent else {}
    language = args.language or (cfg.agent.language if cfg.agent else None)
    prompt = args.prompt or triage_prompt(args.account, args.mailbox, review_only=review_only,
                                          language=language, interactive=False)
    model = args.model or opts.get("model")
    try:
        if agent == "local":
            print(run_local_agent(prompt, args.config or str(cfg.path), review_only, opts, model=model))
            return 0
        return run_cli_agent(agent, prompt, args.config or str(cfg.path), review_only, model,
                             list(opts.get("extra_args", [])) + list(args.agent_arg or []))
    except AgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def setup(args) -> int:
    from .agents import AgentError, setup_agent

    if not args.agent:
        sys.exit("Choose the client with --agent claude|codex|agy|local")
    try:
        for line in setup_agent(args.agent, args.config, args.review_only, dry_run=args.dry_run):
            print(line)
    except AgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def login(args) -> int:
    from .config import load_config
    from .msauth import AuthError, MicrosoftAuth

    cfg = load_config(args.config)
    acct = cfg.account(args.account)
    if acct.type != "graph":
        print(f"Account '{acct.name}' is {acct.type}; only Microsoft 365 (graph) accounts need login.")
        return 1
    try:
        MicrosoftAuth(acct.name, acct.client_id or "", acct.tenant).device_login()
    except AuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Signed in. Token saved for '{acct.name}'.")
    return 0


def main(argv: list[str] | None = None) -> None:
    from .agents import AGENTS

    parser = argparse.ArgumentParser(prog="evolution-mcp", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="serve",
                        choices=["serve", "discover", "check", "setup", "triage", "login", "tray", "admin"])
    parser.add_argument("--config", help=f"config file (default {DEFAULT_CONFIG_PATH})")
    parser.add_argument("--evolution-config-dir", help="discover: Evolution config dir (default ~/.config/evolution)")
    parser.add_argument("--review-only", action="store_true",
                        help="serve/setup: read, score, preview and draft only; no moves or label/flag changes")
    parser.add_argument("--agent", choices=AGENTS, help="setup/triage: which AI to use (default from [agent])")
    parser.add_argument("--account", help="triage: account name from the config")
    parser.add_argument("--mailbox", default="INBOX", help="triage: mailbox (default INBOX)")
    parser.add_argument("--model", help="triage: model name for the chosen agent")
    parser.add_argument("--language", help="triage: language for the summary, e.g. svenska")
    parser.add_argument("--prompt", help="triage: use your own instructions instead of the built-in triage")
    parser.add_argument("--allow-changes", action="store_true",
                        help="triage: let the AI set priorities and run sorting rules (default: review only)")
    parser.add_argument("--agent-arg", action="append",
                        help="triage: extra argument passed to the agent CLI (repeatable)")
    parser.add_argument("--install", action="store_true",
                        help="tray/admin: add an app menu entry (tray: also start at login)")
    parser.add_argument("--no-browser", action="store_true", help="admin: only print the address")
    parser.add_argument("--port", type=int, default=0, help="admin: port (default: random)")
    parser.add_argument("--embedded", action="store_true",
                        help="admin: for the Evolution plugin; print 'URL <address>' and exit when stdin closes")
    parser.add_argument("--dry-run", action="store_true", help="setup: only print what would be done")
    args = parser.parse_args(argv)
    try:
        _dispatch(args)
    except ConfigError as exc:
        sys.exit(f"Config error: {exc}")


def _dispatch(args) -> None:

    if args.command == "discover":
        print(discover(Path(args.evolution_config_dir).expanduser() if args.evolution_config_dir else None))
        return
    if args.command == "check":
        sys.exit(check(args.config))
    if args.command == "setup":
        sys.exit(setup(args))
    if args.command == "admin":
        from .admin import main as admin_main

        sys.exit(admin_main(args.config, install=args.install, no_browser=args.no_browser, port=args.port,
                              embedded=args.embedded))
    if args.command == "tray":
        from .tray import main as tray_main

        sys.exit(tray_main(args.config, install=args.install))
    if args.command == "login":
        if not args.account:
            sys.exit("login needs --account")
        sys.exit(login(args))
    if args.command == "triage":
        if not args.account:
            sys.exit("triage needs --account")
        sys.exit(triage(args))

    from .server import run

    run(args.config, review_only=args.review_only)


if __name__ == "__main__":
    main()

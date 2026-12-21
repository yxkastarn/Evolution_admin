# evolution-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant (a local LLM, Claude,
Codex or Antigravity) **prioritize, sort and
write drafts** for mail in the GNOME **Evolution** mail client on Linux, limited to the mailboxes
you select.

It never sends mail and never deletes mail. Replies are saved as drafts in your Drafts folder;
you review and send them from Evolution.

## How it works

Evolution has no public API for its mail store, so this server talks to the same places
Evolution does:

| Evolution account type | How the server reaches it | What shows up in Evolution |
| --- | --- | --- |
| IMAP (`imapx`) | Connects to the same IMAP server, using the host/user from Evolution's account settings and the password Evolution saved in the GNOME keyring | Moves, read/flag state, **Evolution labels** (IMAP keywords such as `$Labelimportant`), drafts. Visible after Evolution refreshes the folder. |
| Microsoft 365 (`microsoft365`) | Microsoft Graph API, with its own sign-in (see below) | Moves, read/flag state, labels as **Outlook categories** (Important, Later, ...), drafts. Visible after Evolution syncs. |
| On This Computer (local Maildir) | Reads/writes `~/.local/share/evolution/mail/local` | Moves, read/flag state, drafts. Labels are kept in Evolution's own database, so they can't be set from outside; priority uses the flag instead. |

Account details come from `~/.config/evolution/sources/*.source` and the password from the
Secret Service entry with attribute `e-source-uid=<account uid>` (looked up with `secret-tool`).
You can also configure an account by hand.

## Tools

| Tool | What it does |
| --- | --- |
| `list_accounts` | Configured accounts, selected mailboxes, allowed move targets, drafts folder |
| `list_mailboxes` | Checks the selected folders exist, lists all folders on the server |
| `list_messages` | Newest first, with snippet, labels and a priority score; filters: unread, flagged, days, text |
| `get_message` | Full plain-text body, headers and attachment list (does not mark as read) |
| `prioritize_mailbox` | Scores messages high/normal/low with reasons; `apply=true` sets labels/flag |
| `set_priority` | Override the priority of messages |
| `set_labels` | Add/remove Evolution labels: important, work, personal, todo, later, or custom |
| `set_flags` | Read/unread, flagged/unflagged |
| `move_messages` | Move to a selected mailbox or an allowed move target |
| `apply_sort_rules` | Runs the rules from the config; **dry run by default** |
| `create_draft` | New mail or reply (fills recipients, `Re:`, threading headers, quote) saved to Drafts |

There is also a `triage` prompt that walks the assistant through prioritize → sort → draft replies.

### Safety rules

* Only mailboxes listed under `mailboxes` can be read or changed. Any other folder is refused.
* Messages can only be moved to `mailboxes` or `move_targets`.
* Drafts are appended to the drafts folder only. There is no send or delete tool.
* Reading uses `BODY.PEEK`, so messages are not marked as read.
* On servers without IMAP `MOVE`, moves use COPY + `UID EXPUNGE` of just those messages (never a
  plain `EXPUNGE`).

## Priority scoring

Each message starts at 40 and is adjusted. The reasons are returned with every score so the
assistant (and you) can see why, and the assistant can override with `set_priority`.

| Signal | Points |
| --- | --- |
| Sender in `vip_senders` | +35 |
| Urgent keyword in subject / in body | +20 / +8 |
| Sent directly to you (To) / you are not in To or CC | +10 / −5 |
| Sender marked it high / low priority (`X-Priority`, `Importance`) | +10 / −10 |
| Already flagged, unread, part of a conversation | +10, +5, +5 |
| Mailing list / bulk (`List-Id`, `List-Unsubscribe`, `Precedence`) | −25 |
| Automated sender (`Auto-Submitted`, noreply addresses) | −15 |
| Low-priority keyword | −15 |
| Older than 14 days | −10 |

Defaults: ≥ 60 is high (label *Important* + flag), ≤ 25 is low (label *Later*). All of this is
configurable.

## Install

Requires Python 3.11+ and, for keyring passwords, `secret-tool`
(`libsecret-tools` on Debian/Ubuntu, `libsecret` on Fedora/Arch).

```sh
git clone https://github.com/yxkastarn/Evolution_admin.git
cd Evolution_admin
```

Then install with **one** of these. Note the `.` at the end: it means "this folder".

With [uv](https://docs.astral.sh/uv/):

```sh
uv tool install .
```

With pipx (`sudo apt install pipx` on Debian/Ubuntu):

```sh
pipx install .
```

If the shell then says `evolution-mcp: command not found`, the tool folder is not on your PATH
yet: run `uv tool update-shell` (uv) or `pipx ensurepath` (pipx) and open a new terminal.

To update later: `git pull`, then `uv tool install --reinstall .` or `pipx install --force .`.

## Configure

```sh
mkdir -p ~/.config/evolution-mcp
evolution-mcp discover > ~/.config/evolution-mcp/config.toml
$EDITOR ~/.config/evolution-mcp/config.toml   # choose mailboxes, move targets, VIPs, rules
evolution-mcp check                          # tests login and that every folder exists
```

See [`config.example.toml`](config.example.toml) for every option.

Notes:

* **Flatpak Evolution** (Flathub, `org.gnome.Evolution`) is detected automatically: account files
  are read from `~/.var/app/org.gnome.Evolution/config/evolution/sources` and local mail from
  `~/.var/app/org.gnome.Evolution/data/evolution/mail/local` when the native folders don't exist.
  Inside Flatpak, libsecret may keep the password in the sandbox's own keyring file instead of
  GNOME Keyring. The server first asks GNOME Keyring, then tries `secret-tool` inside the
  Evolution sandbox (`flatpak run --command=secret-tool org.gnome.Evolution ...`). If neither
  finds it, set `password_command` or `password_env` for the account.
* In Evolution, the password must be saved ("Remember password") for the keyring lookup to work.
* Accounts that sign in through OAuth2 (for example Gmail or Outlook added via GNOME Online
  Accounts) have no stored password. Create an app password at the provider and use
  `password_command` or `password_env`.
* IMAP folder names are written as the server shows them, e.g. `INBOX/Projects` or
  `INBOX.Projects` depending on the server's separator. `list_mailboxes` shows the exact names.
* Custom labels must also exist in Evolution (Preferences → Mail Preferences → Labels) to be shown
  with a name and colour. The tag is derived from the label name the same way Evolution does it.

## Microsoft 365 accounts

Evolution's Microsoft 365 accounts talk to Microsoft Graph, and so does this server. Evolution
keeps its own sign-in token inside its keyring, which other programs can't use, so this server
signs in separately. You need an app registration once:

1. Open the [Microsoft Entra admin center](https://entra.microsoft.com) → **App registrations** →
   **New registration**. Pick any name. Supported accounts: your organization only (or any, for
   personal accounts too).
2. Under **Authentication**, add the platform **Mobile and desktop applications** and turn on
   **Allow public client flows**.
3. Under **API permissions**, add the Microsoft Graph *delegated* permissions **Mail.ReadWrite**,
   **User.Read** and **offline_access**. Some organizations require an admin to grant consent.
4. Copy the **Application (client) ID** and, if you like, the **Directory (tenant) ID**.

Then in the config (``discover`` writes this block for Microsoft 365 accounts):

```toml
[[accounts]]
name = "pocdev"
evolution_uid = "<uid of the Microsoft 365 mail account>"
client_id = "<Application (client) ID>"
tenant = "<Directory (tenant) ID or your domain>"   # default "organizations"
mailboxes = ["INBOX"]
move_targets = ["Archive"]
```

Sign in once. It shows a code to enter at microsoft.com/devicelogin:

```sh
evolution-mcp login --account pocdev
```

The token is stored in `~/.config/evolution-mcp/tokens/` (only readable by you) and refreshed
automatically. `INBOX`, `Drafts` and `Archive` work whatever language the folders are shown in;
other folders use their display names, with `/` for sub-folders (`Inkorg/Projekt`).

## Admin window

The easiest way to set everything up and run it:

```sh
evolution-mcp admin             # opens the admin window
evolution-mcp admin --install   # adds "Mejlassistent" to the app menu
```

The window (in Swedish) has tabs for:

* **Kör:** pick account, folder, AI and model, start and stop a triage, and read the result.
* **Konton:** add accounts found in Evolution with one click, choose folders, override the IMAP
  server and port, save a password to the keyring, sign in to Microsoft 365, and test the connection.
* **AI:** choose the default AI. For a local LLM, list the models your Ollama or LM Studio has.
* **Prioritering:** VIP senders and keywords.
* **Regler:** sorting rules.

It saves to the same `config.toml` and keeps a `.bak` of the previous version. It refuses to save
settings that would not load. Under the hood it is a small web app on `127.0.0.1` with a random
access token, shown as an app window in Chromium-based browsers or as a tab in your default browser.

## Menu inside Evolution (plugin)

`evolution-plugin/` is an Evolution plugin that adds a **Mejlassistent** menu to the mail view
(in the ☰ menu when Evolution uses a header bar):

* **Kör triage nu:** starts a triage with the default AI and shows the result.
* **Visa körningar:** shows the latest run.
* **Välj AI…:** local LLM, Claude, Codex or agy.
* **Inställningar…:** accounts, folders, priority and rules.

The menu opens the admin window's pages in a window inside Evolution, not in a browser. The plugin
starts `evolution-mcp admin --embedded` the first time you use the menu; that server stops when
Evolution exits. It looks for `evolution-mcp` on `PATH`, then in `~/.local/bin`, or where
`EVOLUTION_MCP_BIN` points.

It needs Evolution installed from your distribution, not the Flatpak, because a Flatpak app can't
load plugins from outside its sandbox. See [docs/byt-till-inbyggd-evolution.md](docs/byt-till-inbyggd-evolution.md)
(Swedish) for moving from the Flatpak without losing mail.

On Arch Linux, build a package so pacman tracks the files (Evolution's headers ship in `evolution`):

```sh
sudo pacman -S --needed base-devel meson
cd evolution-plugin/arch && makepkg -si
```

On Debian or Ubuntu:

```sh
sudo apt install evolution-dev libebook1.2-dev libecal2.0-dev meson ninja-build gcc
meson setup build evolution-plugin
ninja -C build
sudo ninja -C build install   # into Evolution's plugin folder, e.g. /usr/lib/evolution/plugins
```

Restart Evolution. The plugin is listed under Edit → Preferences → Plugins as "Mejlassistent (evolution-mcp)",
where you can turn it off. It builds against Evolution 3.52 and older (GtkUIManager) and 3.56 or
newer (EUIManager); meson picks the right one from the installed version.

## Tray icon

`evolution-mcp tray` puts an icon in the system tray with a menu (in Swedish) to:

* run a triage now for each account (and stop a run in progress)
* start or stop automatic runs every `interval_minutes`
* choose the AI (local LLM, Claude, Codex, agy)
* allow changes, or keep to review and drafts only (the default)
* show the last result, open the settings file, open Evolution, quit

When a run finishes you get a desktop notification. Results are saved in
`~/.local/state/evolution-mcp/last-<account>.txt`.

```sh
evolution-mcp tray              # start the icon
evolution-mcp tray --install    # add it to the app menu and start it at login
```

Optional settings:

```toml
[tray]
accounts = ["pocdev"]     # default: all accounts
mailbox = "INBOX"
interval_minutes = 30     # minimum 5
```

The icon uses the StatusNotifierItem (AppIndicator) standard over D-Bus. KDE, XFCE, Cinnamon,
MATE and Budgie show it as is. GNOME needs the "AppIndicator and KStatusNotifierItem Support"
extension, which Ubuntu turns on by default. It works the same whether Evolution is a Flatpak or not.

## Choose the AI: local LLM, Claude, Codex or agy

You pick which AI does the work. Set a default under `[agent]` in the config, or pass `--agent`.

| `--agent` | What runs | Needs |
| --- | --- | --- |
| `local` | Built-in agent loop that calls the tools directly. Talks to any OpenAI-compatible chat API with tool calling. Mail content stays on your machine. | Ollama (`http://localhost:11434/v1`), LM Studio (`http://localhost:1234/v1`), llama.cpp server, vLLM, ... and a model that supports tool calling. Set `[agent.local] base_url` and `model`. |
| `claude` | Claude Code CLI | `claude` installed and signed in |
| `codex` | OpenAI Codex CLI | `codex` installed and signed in |
| `agy` | Google Antigravity CLI | `agy` installed and signed in |

### One-shot triage

```sh
evolution-mcp triage --account work                       # uses [agent] default
evolution-mcp triage --account work --agent local --model <ollama-model>
evolution-mcp triage --account work --agent claude --language svenska
evolution-mcp triage --account work --agent codex --mailbox INBOX/Projects
evolution-mcp triage --account work --agent agy
```

By default triage runs in **review mode**: the AI can read, score, preview sorting and write
drafts, but cannot move mail or change labels and flags. It reports what it recommends. Add
`--allow-changes` to let it set priorities and run your sorting rules.

How each agent is started:

* `claude`: `claude -p <prompt> --mcp-config <temp file> --allowedTools mcp__evolution`
* `codex`: `codex exec -c mcp_servers.evolution.command=... -c mcp_servers.evolution.args=[...] <prompt>`
* `agy`: adds the server to `~/.gemini/config/mcp_config.json`, then `agy -p <prompt>`. Headless
  `agy` may need tool approval; `--agent-arg=--dangerously-skip-permissions` approves **all** of
  agy's tools (including shell and file writes), so prefer agy's own permission rules.
* Extra flags for any CLI: repeat `--agent-arg=...`, or set `extra_args` under `[agent.<name>]`.

### Use it interactively in your AI client

Register the server once, then chat with the client as usual:

```sh
evolution-mcp setup --agent claude    # runs: claude mcp add --scope user evolution -- ...
evolution-mcp setup --agent codex     # runs: codex mcp add evolution -- ...
evolution-mcp setup --agent agy       # writes ~/.gemini/config/mcp_config.json (backup kept)
```

Add `--review-only` to register the read/draft-only variant, or `--dry-run` to only print what
would be done. Other MCP clients can use the standard `mcpServers` JSON:

```json
{
  "mcpServers": {
    "evolution": {
      "command": "evolution-mcp",
      "args": ["serve", "--config", "/home/you/.config/evolution-mcp/config.toml"]
    }
  }
}
```

Then ask, for example: *"Triage my work INBOX: prioritize, suggest what to move to Newsletters,
and draft replies to anything from customers."*

## Development

```sh
pip install -e '.[dev]'
pytest
```

Integration tests against a real IMAP server run when `EVOLUTION_MCP_TEST_IMAP` is set.
`sudo tests/start-dovecot.sh` starts a throwaway local Dovecot for that (see the script output).

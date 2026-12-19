"""Password lookup: explicit command, environment variable, or Evolution's keyring entry."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess


class CredentialError(RuntimeError):
    pass


def _secret_tool_lookup(cmd: list[str], source_uid: str) -> str | None:
    try:
        result = subprocess.run([*cmd, "lookup", "e-source-uid", source_uid],
                                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout.rstrip("\n")


def lookup_evolution_password(source_uid: str, flatpak: bool = False) -> str | None:
    """Look up the password Evolution saved for an account.

    Native Evolution stores it in the Secret Service (GNOME Keyring); ``secret-tool``
    (package ``libsecret-tools``) reads it without compiled Python bindings.

    Inside Flatpak, libsecret switches to its file backend when the secret portal
    is available (``libsecret/secret-backend.c``), so the password may live in the
    sandbox's own keyring file instead. For Flatpak installs we therefore also run
    ``secret-tool`` inside the Evolution sandbox, if the runtime provides it.
    """
    tool = shutil.which("secret-tool")
    if tool:
        value = _secret_tool_lookup([tool], source_uid)
        if value:
            return value
    if flatpak and shutil.which("flatpak"):
        from .evolution_sources import FLATPAK_APP_ID

        value = _secret_tool_lookup(
            ["flatpak", "run", "--command=secret-tool", FLATPAK_APP_ID], source_uid)
        if value:
            return value
    return None


def run_password_command(command: str) -> str:
    try:
        result = subprocess.run(
            shlex.split(command), capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CredentialError(f"password_command failed: {exc}") from exc
    if result.returncode != 0:
        raise CredentialError(
            f"password_command exited with {result.returncode}: {result.stderr.strip()}"
        )
    return result.stdout.rstrip("\n")


def resolve_password(
    *,
    account_name: str,
    password_command: str | None,
    password_env: str | None,
    evolution_uid: str | None,
    evolution_flatpak: bool = False,
) -> str:
    if password_command:
        return run_password_command(password_command)
    if password_env:
        value = os.environ.get(password_env)
        if value:
            return value
        raise CredentialError(f"Environment variable {password_env} is not set")
    if evolution_uid:
        value = lookup_evolution_password(evolution_uid, flatpak=evolution_flatpak)
        if value:
            return value
    flatpak_hint = (
        " Evolution runs as a Flatpak, where the password may be kept in the sandbox's own "
        "keyring that other programs can't read; then set password_command or password_env."
        if evolution_flatpak else ""
    )
    raise CredentialError(
        f"No password found for account '{account_name}'.{flatpak_hint} Make sure Evolution has "
        "saved the password ('Remember password'), install secret-tool, or set "
        "password_command / password_env in the config. Accounts that sign in with "
        "OAuth2 (e.g. Gmail/Outlook via GNOME Online Accounts) need an app password."
    )

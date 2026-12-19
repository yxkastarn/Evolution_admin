"""Password lookup: explicit command, environment variable, or Evolution's keyring entry."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess


class CredentialError(RuntimeError):
    pass


def lookup_evolution_password(source_uid: str) -> str | None:
    """Look up the password Evolution saved for an account in the Secret Service.

    Uses ``secret-tool`` (package ``libsecret-tools`` on Debian/Ubuntu,
    ``libsecret`` on Fedora/Arch) so no compiled Python bindings are needed.
    """
    tool = shutil.which("secret-tool")
    if not tool:
        return None
    try:
        result = subprocess.run(
            [tool, "lookup", "e-source-uid", source_uid],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout.rstrip("\n")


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
) -> str:
    if password_command:
        return run_password_command(password_command)
    if password_env:
        value = os.environ.get(password_env)
        if value:
            return value
        raise CredentialError(f"Environment variable {password_env} is not set")
    if evolution_uid:
        value = lookup_evolution_password(evolution_uid)
        if value:
            return value
    raise CredentialError(
        f"No password found for account '{account_name}'. Make sure Evolution has "
        "saved the password ('Remember password'), install secret-tool, or set "
        "password_command / password_env in the config. Accounts that sign in with "
        "OAuth2 (e.g. Gmail/Outlook via GNOME Online Accounts) need an app password."
    )

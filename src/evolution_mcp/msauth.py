"""Microsoft identity platform sign-in (OAuth 2.0 device code flow) for Microsoft Graph.

The token is cached per account in ``~/.config/evolution-mcp/tokens/<account>.json``
(mode 0600) and refreshed with the refresh token. Sign in once with
``evolution-mcp login --account <name>``.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCOPES = "offline_access User.Read Mail.ReadWrite"
TOKEN_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "evolution-mcp" / "tokens"


class AuthError(RuntimeError):
    pass


def _post(url: str, data: dict, timeout: float = 30) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read())
        except json.JSONDecodeError:
            raise AuthError(f"Sign-in request failed with HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise AuthError(f"Cannot reach Microsoft sign-in: {exc}") from exc


class TokenStore:
    def __init__(self, account: str, directory: Path | None = None):
        self.path = (directory or TOKEN_DIR) / f"{account}.json"

    def load(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def save(self, token: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(token, fh)
        os.replace(tmp, self.path)


class MicrosoftAuth:
    def __init__(self, account: str, client_id: str, tenant: str = "organizations",
                 authority: str = "https://login.microsoftonline.com", store: TokenStore | None = None):
        if not client_id:
            raise AuthError(
                f"Account '{account}' needs a client_id: register an app in Microsoft Entra ID "
                "(see README, 'Microsoft 365 accounts')."
            )
        self.account = account
        self.client_id = client_id
        self.base = f"{authority.rstrip('/')}/{tenant}/oauth2/v2.0"
        self.store = store or TokenStore(account)

    def _save(self, result: dict) -> dict:
        if "access_token" not in result:
            raise AuthError(f"Sign-in failed: {result.get('error')}: {result.get('error_description', '')}")
        token = {
            "access_token": result["access_token"],
            "refresh_token": result.get("refresh_token"),
            "expires_at": time.time() + int(result.get("expires_in", 3600)) - 120,
        }
        self.store.save(token)
        return token

    def device_login(self, show=print, sleep=time.sleep) -> None:
        start = _post(f"{self.base}/devicecode", {"client_id": self.client_id, "scope": SCOPES})
        if "device_code" not in start:
            desc = start.get("error_description", "")
            hint = ""
            if "AADSTS50059" in desc:
                hint = (" Hint: set tenant = \"<your domain or Directory (tenant) ID>\" for this account "
                        "(the app registration is single-tenant).")
            elif "AADSTS7000218" in desc:
                hint = " Hint: turn on 'Allow public client flows' under Authentication in the app registration."
            elif "AADSTS700016" in desc:
                hint = " Hint: client_id or tenant is wrong (the app was not found in that tenant)."
            raise AuthError(f"Could not start sign-in: {start.get('error')}: {desc}{hint}")
        show(start.get("message") or f"Open {start['verification_uri']} and enter the code {start['user_code']}")
        interval = int(start.get("interval", 5))
        deadline = time.time() + int(start.get("expires_in", 900))
        while time.time() < deadline:
            sleep(interval)
            result = _post(f"{self.base}/token", {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": self.client_id,
                "device_code": start["device_code"],
            })
            error = result.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            self._save(result)
            return
        raise AuthError("Sign-in timed out; run the login command again")

    def access_token(self) -> str:
        token = self.store.load()
        if not token:
            raise AuthError(f"Not signed in. Run: evolution-mcp login --account {self.account}")
        if token.get("expires_at", 0) > time.time():
            return token["access_token"]
        if not token.get("refresh_token"):
            raise AuthError(f"Sign-in expired. Run: evolution-mcp login --account {self.account}")
        result = _post(f"{self.base}/token", {
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "refresh_token": token["refresh_token"],
            "scope": SCOPES,
        })
        if "access_token" not in result:
            raise AuthError(f"Sign-in expired ({result.get('error')}). "
                            f"Run: evolution-mcp login --account {self.account}")
        if not result.get("refresh_token"):
            result["refresh_token"] = token["refresh_token"]
        return self._save(result)["access_token"]

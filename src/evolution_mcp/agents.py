"""Choose which AI runs the mail tools: a local LLM, Claude Code, OpenAI Codex or Antigravity (agy).

* ``local``  - built-in agent loop against any OpenAI-compatible chat API with
               tool calling (Ollama, LM Studio, llama.cpp server, vLLM, ...).
               Mail never leaves your machine except to your mail server.
* ``claude`` - Claude Code CLI (``claude``).
* ``codex``  - OpenAI Codex CLI (``codex``).
* ``agy``    - Google Antigravity CLI (``agy``).

The CLI agents start this package's MCP server themselves.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

AGENTS = ("local", "claude", "codex", "agy")
SERVER_NAME = "evolution"
AGY_MCP_CONFIG = Path.home() / ".gemini" / "config" / "mcp_config.json"


class AgentError(RuntimeError):
    pass


@dataclass
class AgentSettings:
    default: str = "local"
    language: str | None = None
    # per agent: model, extra_args; local also base_url, api_key_env, max_steps, timeout
    options: dict[str, dict] = field(default_factory=dict)

    def get(self, agent: str) -> dict:
        return self.options.get(agent, {})


def parse_agent_settings(raw: dict) -> AgentSettings:
    default = raw.get("default", "local")
    if default not in AGENTS:
        raise ValueError(f"agent.default must be one of {', '.join(AGENTS)}")
    options = {name: dict(raw.get(name, {})) for name in AGENTS}
    for name, opts in options.items():
        extra = opts.get("extra_args", [])
        if not (isinstance(extra, list) and all(isinstance(x, str) for x in extra)):
            raise ValueError(f"agent.{name}.extra_args must be a list of strings")
    return AgentSettings(default=default, language=raw.get("language"), options=options)


def server_command(config_path: str | Path | None, review_only: bool) -> list[str]:
    """Command that starts this MCP server with the current Python interpreter."""
    cmd = [sys.executable, "-m", "evolution_mcp", "serve"]
    if config_path:
        cmd += ["--config", str(Path(config_path).expanduser().resolve())]
    if review_only:
        cmd.append("--review-only")
    return cmd


def _require(binary: str) -> str:
    path = shutil.which(binary)
    if not path:
        raise AgentError(f"'{binary}' was not found on PATH. Install it first or pick another agent.")
    return path


# ---------------------------------------------------------------------------
# Registering the MCP server in each client
# ---------------------------------------------------------------------------

def register_commands(agent: str, server_cmd: list[str]) -> list[list[str]]:
    if agent == "claude":
        return [["claude", "mcp", "add", "--scope", "user", SERVER_NAME, "--", *server_cmd]]
    if agent == "codex":
        return [["codex", "mcp", "add", SERVER_NAME, "--", *server_cmd]]
    return []


def register_agy(server_cmd: list[str], path: Path = AGY_MCP_CONFIG) -> Path:
    """Add/replace our entry in Antigravity's shared MCP config (keeps other servers)."""
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as exc:
            raise AgentError(f"{path} is not valid JSON ({exc}); fix it first") from exc
        shutil.copy2(path, path.with_suffix(".json.bak"))
    data.setdefault("mcpServers", {})[SERVER_NAME] = {"command": server_cmd[0], "args": server_cmd[1:]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def setup_agent(agent: str, config_path: str | None, review_only: bool, dry_run: bool = False) -> list[str]:
    """Register the MCP server with the chosen client. Returns a log of what was done."""
    cmd = server_command(config_path, review_only)
    log: list[str] = []
    if agent == "local":
        return ["The local agent is built in; nothing to register. Configure [agent.local] "
                "(base_url, model) and run: evolution-mcp triage --agent local"]
    if agent == "agy":
        if dry_run:
            return [f"Would add '{SERVER_NAME}' to {AGY_MCP_CONFIG}: {json.dumps(cmd)}"]
        path = register_agy(cmd)
        return [f"Added '{SERVER_NAME}' to {path}"]
    for command in register_commands(agent, cmd):
        log.append("$ " + " ".join(command))
        if not dry_run:
            _require(command[0])
            result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode != 0:
                raise AgentError(f"{command[0]} exited with {result.returncode}: "
                                 f"{(result.stderr or result.stdout).strip()}")
            if result.stdout.strip():
                log.append(result.stdout.strip())
    return log


# ---------------------------------------------------------------------------
# Running a triage with a CLI agent
# ---------------------------------------------------------------------------

def _toml_list(items: list[str]) -> str:
    return "[" + ", ".join(json.dumps(i) for i in items) + "]"


def cli_run_command(agent: str, prompt: str, server_cmd: list[str], *, model: str | None,
                    extra_args: list[str], mcp_config_file: Path | None = None) -> list[str]:
    if agent == "claude":
        cmd = ["claude", "-p", prompt, "--mcp-config", str(mcp_config_file),
               "--allowedTools", f"mcp__{SERVER_NAME}"]
        if model:
            cmd += ["--model", model]
        return cmd + extra_args
    if agent == "codex":
        cmd = ["codex", "exec",
               "-c", f"mcp_servers.{SERVER_NAME}.command={json.dumps(server_cmd[0])}",
               "-c", f"mcp_servers.{SERVER_NAME}.args={_toml_list(server_cmd[1:])}"]
        if model:
            cmd += ["--model", model]
        return cmd + extra_args + [prompt]
    if agent == "agy":
        cmd = ["agy", "-p", prompt]
        if model:
            cmd += ["--model", model]
        return cmd + extra_args
    raise AgentError(f"Unknown CLI agent '{agent}'")


def run_cli_agent(agent: str, prompt: str, config_path: str | None, review_only: bool,
                  model: str | None, extra_args: list[str]) -> int:
    _require(agent)
    server_cmd = server_command(config_path, review_only)
    with tempfile.TemporaryDirectory() as tmp:
        mcp_file = None
        if agent == "claude":
            mcp_file = Path(tmp) / "mcp.json"
            mcp_file.write_text(json.dumps(
                {"mcpServers": {SERVER_NAME: {"command": server_cmd[0], "args": server_cmd[1:]}}}))
        elif agent == "agy":
            # agy reads MCP servers from its shared config file only.
            register_agy(server_cmd)
        cmd = cli_run_command(agent, prompt, server_cmd, model=model, extra_args=extra_args,
                              mcp_config_file=mcp_file)
        return subprocess.run(cmd).returncode


# ---------------------------------------------------------------------------
# Local LLM agent (OpenAI-compatible chat completions with tool calling)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are an email assistant working in the user's Evolution mail client through tools. "
    "Use only the tools to read mail; never guess message contents. Keep answers short and factual."
)


class LocalAgent:
    def __init__(self, server, *, base_url: str, model: str, api_key: str | None = None,
                 max_steps: int = 25, timeout: float = 300.0, tool_result_chars: int = 12000,
                 log=print):
        self.server = server
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.max_steps = max_steps
        self.timeout = timeout
        self.tool_result_chars = tool_result_chars
        self.log = log

    def _tools(self) -> list[dict]:
        tools = asyncio.run(self.server.list_tools())
        return [{
            "type": "function",
            "function": {"name": t.name, "description": t.description or "", "parameters": t.input_schema},
        } for t in tools]

    def _chat(self, messages: list[dict], tools: list[dict]) -> dict:
        body = json.dumps({"model": self.model, "messages": messages, "tools": tools,
                           "tool_choice": "auto", "stream": False}).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(f"{self.base_url}/chat/completions", data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise AgentError(f"LLM API error {exc.code}: {exc.read().decode(errors='replace')[:500]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AgentError(f"Cannot reach the local LLM at {self.base_url}: {exc}") from exc
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError) as exc:
            raise AgentError(f"Unexpected LLM response: {str(data)[:500]}") from exc

    def _call_tool(self, name: str, arguments: str | dict) -> str:
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else (arguments or {})
        except json.JSONDecodeError:
            return f"Error: tool arguments were not valid JSON: {arguments!r}"
        try:
            result = asyncio.run(self.server.call_tool(name, args))
        except Exception as exc:  # tool errors go back to the model
            return f"Error: {exc}"
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        return text[: self.tool_result_chars]

    def run(self, prompt: str) -> str:
        tools = self._tools()
        messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT},
                                {"role": "user", "content": prompt}]
        for _ in range(self.max_steps):
            reply = self._chat(messages, tools)
            calls = reply.get("tool_calls") or []
            messages.append({"role": "assistant", "content": reply.get("content") or "",
                             **({"tool_calls": calls} if calls else {})})
            if not calls:
                return reply.get("content") or ""
            for call in calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                self.log(f"[tool] {name} {fn.get('arguments', '')}"[:300])
                messages.append({"role": "tool", "tool_call_id": call.get("id", name), "name": name,
                                 "content": self._call_tool(name, fn.get("arguments", "{}"))})
        raise AgentError(f"Stopped after {self.max_steps} steps without a final answer")


def run_local_agent(prompt: str, config_path: str | None, review_only: bool, opts: dict,
                    model: str | None = None, log=None) -> str:
    from .server import build_server

    model = model or opts.get("model")
    if not model:
        raise AgentError(
            "No model chosen for the local LLM. Pick one in the admin window (evolution-mcp admin, tab AI), "
            "set [agent.local] model in the config, pass --model, or choose another AI with --agent claude|codex|agy."
        )
    api_key = os.environ.get(opts["api_key_env"]) if opts.get("api_key_env") else None
    server = build_server(config_path, review_only=review_only)
    agent = LocalAgent(server, base_url=opts.get("base_url", "http://localhost:11434/v1"), model=model,
                       api_key=api_key, max_steps=int(opts.get("max_steps", 25)),
                       timeout=float(opts.get("timeout", 300)),
                       log=log or (lambda m: print(m, file=sys.stderr)))
    return agent.run(prompt)

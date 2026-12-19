from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from evolution_mcp import agents
from evolution_mcp.agents import LocalAgent, cli_run_command, register_agy, server_command
from evolution_mcp.config import load_config
from evolution_mcp.server import build_server
from evolution_mcp.service import MailService


class FakeLLM(BaseHTTPRequestHandler):
    """OpenAI-compatible endpoint: first asks for a tool call, then answers."""

    requests: list[dict] = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLLM.requests.append(body)
        if not any(m["role"] == "tool" for m in body["messages"]):
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": "prioritize_mailbox",
                             "arguments": json.dumps({"account": "local", "mailbox": "Inbox",
                                                      "unread_only": False, "since_days": None})}}]}
        else:
            tool_msg = [m for m in body["messages"] if m["role"] == "tool"][-1]
            data = json.loads(tool_msg["content"])
            message = {"role": "assistant",
                       "content": f"Top: {data['messages'][0]['subject']}"}
        payload = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_llm():
    srv = HTTPServer(("127.0.0.1", 0), FakeLLM)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    FakeLLM.requests = []
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def test_local_agent_runs_tools(fake_llm, maildir_config):
    server = build_server(str(maildir_config), service=MailService(load_config(maildir_config)),
                          review_only=True)
    agent = LocalAgent(server, base_url=fake_llm, model="test-model", log=lambda m: None)
    answer = agent.run("triage please")
    assert answer.startswith("Top: URGENT")
    first = FakeLLM.requests[0]
    names = {t["function"]["name"] for t in first["tools"]}
    assert "create_draft" in names and "move_messages" not in names  # review mode
    assert first["model"] == "test-model"


def test_review_mode_blocks_changes(maildir_config):
    import asyncio

    from mcp.server.mcpserver.exceptions import ToolError

    server = build_server(str(maildir_config), service=MailService(load_config(maildir_config)),
                          review_only=True)
    with pytest.raises(ToolError, match="review mode"):
        asyncio.run(server.call_tool("apply_sort_rules", {"account": "local", "mailbox": "Inbox",
                                                          "dry_run": False}))


def test_cli_commands():
    cmd = server_command("/tmp/c.toml", review_only=True)
    assert cmd[1:] == ["-m", "evolution_mcp", "serve", "--config", "/tmp/c.toml", "--review-only"]

    claude = cli_run_command("claude", "P", cmd, model="opus", extra_args=[], mcp_config_file="/x.json")
    assert claude[:3] == ["claude", "-p", "P"] and "--mcp-config" in claude
    assert claude[claude.index("--allowedTools") + 1] == "mcp__evolution"

    codex = cli_run_command("codex", "P", cmd, model=None, extra_args=["--x"])
    assert codex[:2] == ["codex", "exec"] and codex[-1] == "P" and "--x" in codex
    assert any(a.startswith("mcp_servers.evolution.args=[") for a in codex)

    agy = cli_run_command("agy", "P", cmd, model="m1", extra_args=[])
    assert agy == ["agy", "-p", "P", "--model", "m1"]


def test_register_agy_keeps_other_servers(tmp_path):
    path = tmp_path / "mcp_config.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    register_agy(["python", "-m", "evolution_mcp", "serve"], path)
    data = json.loads(path.read_text())
    assert data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["evolution"] == {"command": "python", "args": ["-m", "evolution_mcp", "serve"]}
    assert (tmp_path / "mcp_config.json.bak").exists()


def test_agent_settings(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[agent]\ndefault = "codex"\nlanguage = "svenska"\n[agent.local]\nmodel = "qwen"\n')
    c = load_config(cfg)
    assert c.agent.default == "codex" and c.agent.get("local")["model"] == "qwen"
    cfg.write_text('[agent]\ndefault = "gpt"\n')
    with pytest.raises(Exception, match="agent.default"):
        load_config(cfg)
    assert agents.AGENTS == ("local", "claude", "codex", "agy")

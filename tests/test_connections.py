import json
import sys
from pathlib import Path

import pytest

from nexo import agents, config, connections, graph, store

TOKEN = "ghp_SuperSecretValue123"


@pytest.fixture(autouse=True)
def fake_vault(monkeypatch):
    vault = {}
    monkeypatch.setattr(connections, "_kr_get", lambda n: vault.get(n))
    monkeypatch.setattr(connections, "_kr_set", lambda n, v: vault.__setitem__(n, v))
    monkeypatch.setattr(connections, "_kr_del", lambda n: vault.pop(n, None))
    return vault


def test_token_value_lives_only_in_the_vault(fake_vault):
    connections.set_secret("github", "GITHUB_TOKEN", TOKEN, "repo access")
    on_disk = (config.home() / "secrets.json").read_text(encoding="utf-8")
    assert TOKEN not in on_disk and "GITHUB_TOKEN" in on_disk
    assert fake_vault["github"] == TOKEN
    connections.set_secret("github", "GH_TOKEN", None, "renamed env only")  # metadata edit keeps the value
    assert fake_vault["github"] == TOKEN and connections.secrets()["github"]["env"] == "GH_TOKEN"
    connections.delete_secret("github")
    assert "github" not in fake_vault and "github" not in connections.secrets()


@pytest.mark.parametrize("name, env", [("Bad Name", "OK"), ("ok", "BAD-DASH"), ("ok", "1BAD")])
def test_secret_validation(name, env):
    with pytest.raises(ValueError):
        connections.set_secret(name, env, "value")


def test_env_name_is_uppercased_for_you():
    connections.set_secret("ok", "github_token", "value")
    assert connections.secrets()["ok"]["env"] == "GITHUB_TOKEN"


def test_mcp_validation_and_unknown_token_reference():
    with pytest.raises(ValueError):
        connections.save_mcp("x", {"type": "stdio"})
    with pytest.raises(ValueError):
        connections.save_mcp("x", {"type": "http", "url": "ftp://nope"})
    with pytest.raises(ValueError, match="Unknown token"):
        connections.save_mcp("gh", {"type": "stdio", "command": "npx", "env": {"GITHUB_TOKEN": "${secret:github}"}})


def _github_server(scope=None, agents_=None):
    connections.set_secret("github", "GITHUB_TOKEN", TOKEN)
    connections.save_mcp("github", {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"],
                                    "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "${secret:github}"},
                                    "scope": scope, "agents": agents_ or ["claude", "codex"]})


def test_claude_gets_a_temp_mcp_file_that_is_deleted(repo):
    _github_server()
    access = connections.resolve("claude", str(repo), ["github"], ["github"])
    assert access.args[0] == "--mcp-config"
    path = Path(access.args[1])
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["mcpServers"]["github"]["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"] == TOKEN
    assert access.env == {"GITHUB_TOKEN": TOKEN} and TOKEN in access.redact
    assert TOKEN not in " ".join(access.args)            # value is in the file, not on the command line
    access.cleanup()
    assert not path.exists()


def test_codex_http_token_travels_by_env_var_not_args(repo):
    connections.set_secret("linear", "LINEAR_API_KEY", TOKEN)
    connections.save_mcp("linear", {"type": "http", "url": "https://mcp.linear.app/mcp", "bearer_secret": "linear"})
    access = connections.resolve("codex", str(repo), ["linear"], [])
    joined = " ".join(access.args)
    assert 'mcp_servers.linear.url="https://mcp.linear.app/mcp"' in joined
    assert "bearer_token_env_var" in joined and TOKEN not in joined
    assert access.env["NEXO_MCP_LINEAR_TOKEN"] == TOKEN


def test_kimi_gets_tokens_but_no_mcp(repo):
    _github_server()
    access = connections.resolve("kimi", str(repo), ["github"], ["github"])
    assert access.args == [] and access.env == {"GITHUB_TOKEN": TOKEN}


def test_scope_and_least_privilege(repo, tmp_path):
    _github_server(scope=[str(tmp_path / "other-repo")])
    assert connections.available(str(repo))["mcp"] == []
    access = connections.resolve("claude", str(repo), ["github"], [])
    assert access.args == []                              # out of scope: not given
    assert connections.resolve("claude", str(repo), None, None).env == {}  # nothing selected: nothing given


def test_tokens_are_redacted_from_worker_logs(repo, monkeypatch):
    connections.set_secret("github", "GITHUB_TOKEN", TOKEN)
    leaky = agents.Agent(
        "leaky", sys.executable,
        worker=lambda p, cwd, opts=None: ([sys.executable, "-c",
                                           "import os; print('token is', os.environ['GITHUB_TOKEN']); open('hello.txt','w').write('x')"], None),
        reviewer=lambda p, cwd, opts=None: ([sys.executable, "-c", "print('VERDICT: APPROVE')"], None),
    )
    monkeypatch.setitem(agents.AGENTS, "leaky", leaky)
    task_id = graph.start("Create hello.txt", repo, "leaky", None, options={"secrets": ["github"]})
    log = (config.logs_dir(task_id) / "worker-1.log").read_text(encoding="utf-8")
    assert "token is ••••" in log and TOKEN not in log
    assert "env: GITHUB_TOKEN" in log
    assert store.get(task_id)["status"] == "awaiting_approval"


def test_import_moves_inline_tokens_into_the_vault(tmp_path, monkeypatch, fake_vault):
    appdata = tmp_path / "appdata"
    (appdata / "Claude").mkdir(parents=True)
    (appdata / "Claude" / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {
        "GitHub": {"command": "npx", "args": ["-y", "server-github"], "env": {"GITHUB_TOKEN": TOKEN, "LOG_LEVEL": "info"}},
    }}), encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    found = connections.discover()
    assert found[0]["name"] == "GitHub" and found[0]["inline_secrets"] == ["GITHUB_TOKEN"]
    assert TOKEN not in json.dumps(found)                  # discovery never returns values
    connections.import_server("Claude Desktop", "GitHub")
    server = connections.mcp_servers()["github"]
    assert server["env"]["GITHUB_TOKEN"] == "${secret:github-github-token}" and server["env"]["LOG_LEVEL"] == "info"
    assert fake_vault["github-github-token"] == TOKEN
    assert TOKEN not in (config.home() / "mcp.json").read_text(encoding="utf-8")

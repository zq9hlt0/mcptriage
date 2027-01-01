import json

from mcptriage.configcheck import check_config_text

UNSET = "${MCPTRIAGE_UNSET}"
SPEC = {"command": "python", "args": ["--key=" + UNSET], "env": {"K": UNSET},
        "headers": {"Authorization": "Bearer " + UNSET}}


def refs(spec, path, key="mcpServers"):
    return [f.title.split(" references ")[0]
            for f in check_config_text(json.dumps({key: {"s": spec}}), path)
            if f.code == "CFG_ENV_UNSET"]


def test_unset_variable_is_found_where_claude_code_expands(monkeypatch, tmp_path):
    monkeypatch.delenv("MCPTRIAGE_UNSET", raising=False)
    for name in (".mcp.json", ".claude.json"):
        assert refs(SPEC, str(tmp_path / name)) == [
            "server 's' args[0]", "server 's' env 'K'", "server 's' headers 'Authorization'"]
    path = str(tmp_path / ".mcp.json")
    assert refs({"command": UNSET}, path) == ["server 's' command"]
    assert refs({"type": "http", "url": "https://h/" + UNSET}, path) == ["server 's' url"]


def test_defaults_and_set_variables_are_quiet(monkeypatch, tmp_path):
    monkeypatch.setenv("MCPTRIAGE_SET", "")
    monkeypatch.delenv("MCPTRIAGE_UNSET", raising=False)
    spec = {"command": "python", "args": ["${MCPTRIAGE_UNSET:-x}", "${MCPTRIAGE_UNSET:-}",
                                          "${MCPTRIAGE_SET}", "${CLAUDE_PLUGIN_ROOT}/a"]}
    assert refs(spec, str(tmp_path / ".mcp.json")) == []


def test_other_clients_files_are_left_alone(monkeypatch, tmp_path):
    monkeypatch.delenv("MCPTRIAGE_UNSET", raising=False)
    for name in ("claude_desktop_config.json", "mcp.json", "config.json"):
        assert refs(SPEC, str(tmp_path / name)) == []
    assert refs(SPEC, "<config>") == []
    assert refs(SPEC, str(tmp_path / ".mcp.json"), key="servers") == []


def test_project_dir_is_filled_only_for_a_plugin(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    spec = {"command": "python", "args": ["${CLAUDE_PROJECT_DIR}"]}
    path = str(tmp_path / ".mcp.json")
    assert refs(spec, path) == ["server 's' args[0]"]
    (tmp_path / ".claude-plugin").mkdir()
    assert refs(spec, path) == []

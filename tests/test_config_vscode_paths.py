"""VS Code reads mcp.json as JSONC and starts servers from a known folder."""

import json

import pytest

from mcptriage.configcheck import check_config_file, check_config_text

JSONC = """{
  // a comment with "quotes" and a // second marker
  "servers": {
    "s": {"type": "http", "url": "https://h/a//b/*c*/", /* inline */ },
  },
}
"""


def codes(findings):
    return [f.code for f in findings]


def config(tmp_path, spec, key="servers", folder=".vscode"):
    (tmp_path / folder).mkdir(exist_ok=True)
    path = tmp_path / folder / "mcp.json"
    path.write_text(json.dumps({key: {"s": spec}}))
    return str(path)


def script(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.sh").write_text("")


def test_vscode_format_accepts_comments_and_trailing_commas():
    assert check_config_text(JSONC) == []


@pytest.mark.parametrize("text", [
    '{"mcpServers": {"s": {"url": "https://h"},}}',
    '{"mcpServers": {"s": {"url": "https://h"}}} // note',
])
def test_other_formats_stay_strict(text):
    assert codes(check_config_text(text)) == ["CFG_JSON_ERROR"]


@pytest.mark.parametrize("text, line", [
    ('{\n // c\n "servers": {"s": {"url": "u"} "t": {}}\n}', 3),
    ('{"servers": {"s": [,]}}', 1),
    ('{"servers": {}} /* never closed', 1),
])
def test_vscode_format_still_reports_real_errors_in_place(text, line):
    found = check_config_text(text)
    assert codes(found) == ["CFG_JSON_ERROR"]
    assert found[0].evidence.split(":")[1] == str(line)


def test_comments_do_not_hide_repeated_keys():
    text = '{"servers": {}, "servers": {}, // again\n}'
    assert codes(check_config_text(text)) == ["CFG_JSON_DUPLICATE_KEY"]


@pytest.mark.parametrize("key, folder", [("servers", ".vscode"), ("mcpServers", "conf")])
def test_relative_command_is_found_from_cwd(tmp_path, monkeypatch, key, folder):
    base = tmp_path if key == "servers" else tmp_path / folder
    script(base / "tools")
    cwd = "tools" if key == "servers" else str(base / "tools")
    path = config(tmp_path, {"command": "./run.sh", "cwd": cwd}, key, folder)
    monkeypatch.chdir("/")
    assert check_config_file(path) == []
    (base / "tools" / "run.sh").unlink()
    assert codes(check_config_file(path)) == ["CFG_COMMAND_MISSING"]


def test_missing_cwd_is_reported_once(tmp_path):
    path = config(tmp_path, {"command": "./run.sh", "cwd": str(tmp_path / "gone")})
    assert codes(check_config_file(path)) == ["CFG_CWD_MISSING"]


@pytest.mark.parametrize("cwd", ["${workspaceFolder}/x", "${env:HOME}"])
def test_cwd_filled_in_by_the_client_is_not_checked(tmp_path, monkeypatch, cwd):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert check_config_file(config(tmp_path, {"command": "./run.sh", "cwd": cwd})) == []


def test_workspace_folder_is_the_default(tmp_path, monkeypatch):
    script(tmp_path)
    path = config(tmp_path, {"command": "./run.sh"})
    monkeypatch.chdir("/")
    assert check_config_file(path) == []


def test_home_is_the_default_outside_a_workspace_and_tilde_expands(tmp_path, monkeypatch):
    home = tmp_path / "home"
    script(home / "bin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for spec in ({"command": "bin/run.sh"}, {"command": "~/bin/run.sh"},
                 {"command": "./run.sh", "cwd": "~/bin"}, {"command": "./run.sh", "cwd": "bin"}):
        assert check_config_file(config(tmp_path, spec, folder="User")) == [], spec


@pytest.mark.parametrize("cwd", ["server", "~/server"])
def test_relative_cwd_of_other_clients_is_not_guessed(tmp_path, cwd):
    path = config(tmp_path, {"command": "./run.sh", "cwd": cwd}, "mcpServers", ".cursor")
    assert check_config_file(path) == []

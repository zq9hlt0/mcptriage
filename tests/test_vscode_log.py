"""Lines a VS Code MCP output channel adds around the protocol traffic."""

import json

from mcptriage.rules import diagnose
from mcptriage.transcript import parse_text

AT = "2026-01-05 10:00:00.000 "


def rpc(direction, **message):
    return AT + "[debug] [%s] %s" % (direction, json.dumps(dict(message, jsonrpc="2.0")))


def codes(lines, **kwargs):
    return [f.code for f in diagnose(parse_text("\n".join(lines)), **kwargs)]


INIT = rpc("editor -> server", id=1, method="initialize", params={"protocolVersion": "2025-11-25"})


def test_stderr_and_client_status_lines_are_not_stdout_pollution():
    lines = [
        AT + "[info] Connection state: Running",
        INIT,
        AT + "[warning] [server stderr] env: node: No such file or directory",
        AT + "[info] Connection state: Error Process exited with code 127",
    ]
    assert codes(lines) == ["INITIALIZE_UNANSWERED"]


def test_json_rpc_quoted_on_stderr_is_not_a_response():
    reply = json.dumps({"jsonrpc": "2.0", "id": 4, "error": {"code": -32601, "message": "no"}})
    lines = [
        AT + "[info] Connection state: Running",
        AT + "[warning] [server stderr] API error response: " + reply,
        AT + "[info] Discovered 30 tools",
        AT + "[warning] [server stderr] API error response: " + reply,
    ]
    session = parse_text("\n".join(lines))
    assert session.parsed == []
    assert codes(lines) == ["NO_PROTOCOL_MESSAGES"]


def test_vscode_report_of_bad_stdout_is_still_flagged():
    lines = [INIT, AT + '[warning] Failed to parse message: "Starting server...\\n"']
    assert "STDIO_POLLUTION" in codes(lines)


def test_same_line_shape_without_vscode_markers_is_still_flagged():
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    response = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {"tools": {}}}})
    lines = [request, AT + "[info] Server listening", response]
    assert "STDIO_POLLUTION" in codes(lines)

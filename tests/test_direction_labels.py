"""Client and server number their requests separately; log labels tell them apart."""
import json

import pytest

from mcptriage.rules import diagnose
from mcptriage.transcript import parse_text

STYLES = {
    "claude": ("Message from client: ", "Message from server: ", " { metadata: undefined }"),
    "vscode": ("[editor -> server] ", "[server -> editor] ", ""),
}
TOOL = {"name": "read", "inputSchema": {"type": "object", "required": ["path"],
                                        "properties": {"path": {"type": "string"}}}}


def req(ident, method, params=None):
    message = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        message["params"] = params
    return message


def res(ident, result):
    return {"jsonrpc": "2.0", "id": ident, "result": result}


INIT = [("c", req(0, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})),
        ("s", res(0, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}})),
        ("c", {"jsonrpc": "2.0", "method": "notifications/initialized"})]
LIST = ("c", req(1, "tools/list"))
ROOTS = [("s", req(1, "roots/list")), ("c", res(1, {"roots": []}))]
LISTED = ("s", res(1, {"tools": [TOOL]}))


def codes(style, events, unlabelled=()):
    client, server, suffix = STYLES[style]
    lines = []
    for number, (side, message) in enumerate(events):
        label = client if side == "c" else server
        if number in unlabelled:
            label, end = "", ""
        else:
            end = suffix
        lines.append("2026-01-01T00:00:00Z [fs] [debug] " + label + json.dumps(message) + end)
    return {f.code for f in diagnose(parse_text("\n".join(lines)))}


@pytest.mark.parametrize("style", STYLES)
def test_a_server_request_sharing_an_id_is_quiet(style):
    assert codes(style, INIT + [LIST] + ROOTS + [LISTED]) == set()


@pytest.mark.parametrize("style", STYLES)
def test_the_reply_to_a_server_request_does_not_answer_the_list(style):
    found = codes(style, INIT + [LIST] + ROOTS)
    assert "TOOLS_LIST_HANG" in found
    assert "DIRECTION_AMBIGUOUS" not in found


@pytest.mark.parametrize("style", STYLES)
def test_schema_evidence_survives_a_server_ping(style):
    events = INIT + [LIST, LISTED, ("s", req(1, "ping")), ("c", res(1, {})),
                     ("c", req(2, "tools/call", {"name": "read", "arguments": {}})),
                     ("s", {"jsonrpc": "2.0", "id": 2, "error": {"code": -32602, "message": "bad"}})]
    assert "TOOL_CALL_ARG_MISMATCH" in codes(style, events)


@pytest.mark.parametrize("side,cancelled", [("c", True), ("s", False)])
def test_only_the_requester_can_cancel(side, cancelled):
    notice = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}}
    found = codes("vscode", INIT + [LIST, ("s", req(1, "roots/list")), (side, notice)])
    assert ("TOOLS_LIST_CANCELLATION_OBSERVED" in found) is cancelled


def test_a_partly_labelled_capture_is_not_trusted():
    found = codes("claude", INIT + [LIST] + ROOTS + [LISTED], unlabelled={len(INIT)})
    assert {"TOOLS_LIST_HANG", "DIRECTION_AMBIGUOUS"} <= found


def test_a_label_inside_a_message_is_not_a_label():
    message = req(1, "tools/list", {"note": "[server -> editor] "})
    session = parse_text("x " + json.dumps(message))
    assert session.messages[0].sender is None

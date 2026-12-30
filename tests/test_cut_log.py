"""Claude Desktop logs long messages with the middle cut out."""
import json

from mcptriage.rules import diagnose
from mcptriage.transcript import parse_text

SCHEMA = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
TOOLS = [{"name": "tool_%d" % i, "description": "Reads thing %d from the store" % i,
          "inputSchema": SCHEMA} for i in range(8)]
MARK = "...[900 chars truncated]..."


def line(side, obj, cut=None):
    body = json.dumps(obj, separators=(",", ":"))
    if cut:
        body = body[:cut[0]] + MARK + body[-cut[1]:]
    return "2026-06-09T06:15:26.280Z [cal] [info] Message from %s: %s { metadata: undefined }" % (side, body)


def request(method, msg_id, params=None):
    return {"method": method, "params": params or {}, "jsonrpc": "2.0", "id": msg_id}


def reply(msg_id, result, id_last=False):
    if id_last:
        return {"result": result, "jsonrpc": "2.0", "id": msg_id}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
               "serverInfo": {"name": "cal", "version": "1"}, "instructions": "Use it well. " * 30}
OPENING = [line("client", request("initialize", 0)), line("server", reply(0, INIT_RESULT)),
           line("client", {"method": "notifications/initialized", "jsonrpc": "2.0"}),
           line("client", request("tools/list", 1))]


def codes(lines):
    return sorted(f.code for f in diagnose(parse_text("\n".join(lines) + "\n")))


def test_cut_tool_list_is_not_noise_or_a_hang():
    for id_last in (False, True):
        cut = line("server", reply(1, {"tools": TOOLS}, id_last), cut=(150, 110))
        assert codes(OPENING + [cut, line("client", request("tools/call", 2, {"name": "tool_1", "arguments": {"id": "1"}})),
                                line("server", reply(2, {"content": []}))]) == ["LOG_TRUNCATED"]


def test_cut_initialize_reply_is_not_unanswered():
    lines = [OPENING[0], line("server", reply(0, INIT_RESULT), cut=(90, 60))] + OPENING[2:]
    lines.append(line("server", reply(1, {"tools": TOOLS})))
    assert codes(lines) == ["LOG_TRUNCATED"]


def test_cut_reply_for_another_request_does_not_hide_a_hang():
    other = line("server", reply(7, {"tools": TOOLS}), cut=(150, 110))
    assert "TOOLS_LIST_HANG" in codes(OPENING + [other])


def test_cut_that_still_parses_does_not_shrink_the_catalog():
    # From inside one description to inside a later one: valid JSON, tools lost.
    body = line("server", reply(1, {"tools": TOOLS}))
    start = body.index("thing 1 from")
    end = body.index("thing 6 from")
    merged = body[:start] + MARK + body[end:]
    call = line("client", request("tools/call", 2, {"name": "tool_1", "arguments": {}}))
    failed = line("server", {"jsonrpc": "2.0", "id": 2, "error": {"code": -32602, "message": "bad"}})
    found = codes(OPENING + [merged, call, failed])
    assert found == ["LOG_TRUNCATED", "TOOL_CALL_PROTOCOL_ERROR"]


def test_cut_arguments_are_not_checked_against_the_schema():
    text = {"type": "object", "properties": {"a": {"type": "string"}, "id": {"type": "string"},
                                             "z": {"type": "string"}}, "required": ["id"]}
    listed = line("server", reply(1, {"tools": [{"name": "save", "inputSchema": text}]}))
    call = line("client", request("tools/call", 2, {"name": "save",
                "arguments": {"a": "x" * 40, "id": "1", "z": "y" * 40}}))
    cut = call[:call.index("xxxx") + 4] + MARK + call[call.index("yyyy"):]
    failed = line("server", {"jsonrpc": "2.0", "id": 2, "error": {"code": -32602, "message": "bad"}})
    assert codes(OPENING + [listed, cut, failed]) == ["TOOL_CALL_PROTOCOL_ERROR"]


def test_marker_in_an_unlabelled_line_is_still_noise():
    noise = "loading ...[12 chars truncated]... {half"
    listed = line("server", reply(1, {"tools": TOOLS}))
    assert codes(OPENING + [noise, listed]) == ["STDIO_POLLUTION"]


def test_marker_inside_a_tool_result_is_ordinary_content():
    lines = OPENING + [line("server", reply(1, {"tools": TOOLS})),
                       line("client", request("tools/call", 2, {"name": "tool_1", "arguments": {"id": "1"}})),
                       line("server", reply(2, {"content": [{"type": "text", "text": "a" + MARK + "b"}]}))]
    assert codes(lines) == []


def test_error_reply_to_a_cut_tool_call_is_still_reported():
    call = line("client", request("tools/call", 2, {"name": "tool_1", "arguments": {"tags": ["abcdefgh"] * 80}}))
    # Cut at element boundaries so that what is left does not parse.
    cut = call[:call.index('"abcdefgh",') + 11] + MARK + call[call.rindex('"abcdefgh"]') - 1:]
    listed = line("server", reply(1, {"tools": TOOLS}))
    error = line("server", {"jsonrpc": "2.0", "id": 2, "error": {"code": -32603, "message": "boom"}})
    failed = line("server", reply(2, {"content": [], "isError": True}))
    assert codes(OPENING + [listed, cut, error]) == ["TOOL_CALL_PROTOCOL_ERROR"]
    assert codes(OPENING + [listed, cut, failed]) == ["TOOL_CALL_FAILED"]


def test_reply_to_another_cut_request_is_not_an_orphan():
    read = line("client", request("resources/read", 2, {"uris": ["abcdefgh"] * 80}))
    cut = read[:read.index('"abcdefgh",') + 11] + MARK + read[read.rindex('"abcdefgh"]') - 1:]
    listed = line("server", reply(1, {"tools": TOOLS}))
    assert codes(OPENING + [listed, cut, line("server", reply(2, {"contents": []}))]) == ["LOG_TRUNCATED"]

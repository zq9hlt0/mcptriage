"""Logs appended across client restarts hold several connections."""
import json

import pytest

from mcptriage.cli import main
from mcptriage.transcript import parse_text, split_sessions


def init(i=0):
    return {"id": i, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}


def opened(i=0, tools=True):
    return {"id": i, "result": {"protocolVersion": "2025-11-25",
                                "capabilities": {"tools": {}} if tools else {}}}


DONE = {"method": "notifications/initialized"}
LIST = {"id": 1, "method": "tools/list"}
TOOLS = {"id": 1, "result": {"tools": [{"name": "x", "inputSchema": {"type": "object"}}]}}
HEALTHY = [init(), opened(), DONE, LIST, TOOLS]
HUNG = [init(), opened(), DONE, LIST]
CHATTER = "2026-01-01T00:00:00Z [x] [info] Initializing server..."
CLOSED = "2026-01-01T00:00:01Z [x] [error] Server disconnected"


def client_log(*sessions):
    rows = []
    for session in sessions:
        rows.append(CHATTER)
        for message in session:
            if isinstance(message, str):
                rows.append(message)
                continue
            who = "client" if "method" in message else "server"
            rows.append("2026-01-01T00:00:00Z [x] [info] Message from %s: %s { metadata: undefined }"
                        % (who, json.dumps(dict(message, jsonrpc="2.0"))))
    return "\n".join(rows) + "\n"


def run(tmp_path, capsys, text, *args):
    path = tmp_path / "client.log"
    path.write_text(text)
    status = main(["diagnose", str(path), "--format", "json", *args])
    return status, json.loads(capsys.readouterr().out)


def codes(payload, session=None):
    return [f["code"] for f in payload["findings"] if session is None or f["session"] == session]


def test_restarts_are_not_pollution_or_reused_ids(tmp_path, capsys):
    status, out = run(tmp_path, capsys, client_log(HEALTHY, HEALTHY, HEALTHY))
    assert status == 0 and out["findings"] == []
    assert [s["session"] for s in out["sessions"]] == [1, 2, 3]


def test_old_failure_is_labelled_and_latest_is_clean(tmp_path, capsys):
    text = client_log(HUNG, HEALTHY)
    status, out = run(tmp_path, capsys, text)
    assert status == 1
    assert codes(out, 1) == ["TOOLS_LIST_HANG"] and codes(out, 2) == []
    assert out["findings"][0]["severity"] == "high"
    status, out = run(tmp_path, capsys, text, "--latest-session")
    assert status == 0 and out["findings"] == []
    assert out["sessions"] == [{"session": 2, "start_line": 7, "finding_count": 0}]


def test_latest_failure_is_reported(tmp_path, capsys):
    status, out = run(tmp_path, capsys, client_log(HEALTHY, [init(), opened(tools=False), DONE]), "--latest-session")
    assert status == 1 and codes(out, 2) == ["MISSING_TOOLS_CAPABILITY"]


def test_output_before_a_crash_restart_stays_reported(tmp_path, capsys):
    crashed = [init(), "Traceback (most recent call last):"]
    status, out = run(tmp_path, capsys, client_log(crashed, HEALTHY))
    assert status == 1
    assert "STDIO_POLLUTION" in codes(out, 1) and codes(out, 2) == []


def test_boundaries(tmp_path):
    def count(*messages):
        return len(split_sessions(parse_text(client_log(messages))))

    failed = {"id": 0, "error": {"code": -32602, "message": "unsupported version"}}
    assert count(init(0), failed, init(5), opened(5), DONE) == 1  # retry, same connection
    assert count(init(0), failed, init(0), opened(0)) == 2  # id starts over
    assert count({"id": 9, "method": "server/discover"}, init(0), opened(0)) == 1
    assert count({"method": "notifications/message"}, init(0), opened(0)) == 1
    assert count(LIST, TOOLS, init(0), opened(0)) == 2  # log begins mid-session
    assert count(init(0), init(0)) == 2  # never answered, then restarted


def test_single_session_output_is_unchanged(tmp_path, capsys):
    path = tmp_path / "one.log"
    path.write_text(client_log(HEALTHY))
    assert main(["diagnose", str(path), "--latest-session"]) == 0
    assert capsys.readouterr().out == "mcptriage: no problems found in %s\n" % path


def test_text_lists_sessions_newest_first(tmp_path, capsys):
    path = tmp_path / "two.log"
    path.write_text(client_log(HUNG, HEALTHY))
    main(["diagnose", str(path)])
    out = capsys.readouterr().out
    assert "session 2 (latest) from line 7: no problems found" in out
    assert "session 1 from line 2: 1 finding(s)" in out
    assert "== session 1 ==" in out


def test_client_lines_around_a_dropped_connection_are_not_pollution(tmp_path, capsys):
    dropped = [init(), CLOSED]
    status, out = run(tmp_path, capsys, client_log(dropped, dropped, HEALTHY))
    assert "STDIO_POLLUTION" not in codes(out)


def test_config_findings_are_not_listed_under_a_session(tmp_path, capsys):
    path = tmp_path / "two.log"
    path.write_text(client_log(HUNG, HEALTHY))
    config = tmp_path / "mcp.json"
    config.write_text('{"mcpServers": {"x": {}}}')
    main(["diagnose", str(path), "--config", str(config)])
    out = capsys.readouterr().out
    assert out.index("== session 1 ==") < out.index("== client config ==") < out.index("CFG_")


def test_crash_at_startup_is_reported_wherever_it_is(tmp_path, capsys):
    crashed = [init(), "Traceback (most recent call last):", CLOSED]
    for text, session in ((client_log(HEALTHY, crashed), 2), (client_log(crashed, HEALTHY), 1)):
        status, out = run(tmp_path, capsys, text)
        assert status == 1
        assert sorted(codes(out, session)) == ["INITIALIZE_UNANSWERED", "STDIO_POLLUTION"]
        pollution = next(f for f in out["findings"] if f["code"] == "STDIO_POLLUTION")
        assert pollution["title"].startswith("1 line(s)")  # not the client's own line
    status, out = run(tmp_path, capsys, client_log(HEALTHY, crashed), "--latest-session")
    assert status == 1 and "INITIALIZE_UNANSWERED" in codes(out, 2)


def test_crash_in_a_single_session_capture(tmp_path, capsys):
    path = tmp_path / "one.log"
    path.write_text(client_log([init(), "Traceback (most recent call last):"]))
    assert main(["diagnose", str(path)]) == 1
    out = capsys.readouterr().out
    assert "INITIALIZE_UNANSWERED" in out and "STDIO_POLLUTION" in out


def test_only_the_last_initialize_decides(tmp_path, capsys):
    failed = {"id": 0, "error": {"code": -32603, "message": "boom"}}
    status, out = run(tmp_path, capsys, client_log([init(0), failed]))
    assert status == 1 and [f["code"] for f in out["findings"]] == ["INITIALIZE_ERROR"]
    retried = [init(0), failed, init(5), opened(5), DONE]
    status, out = run(tmp_path, capsys, client_log(retried))
    assert not {"INITIALIZE_ERROR", "INITIALIZE_UNANSWERED"} & {f["code"] for f in out["findings"]}


def rpc(**fields):
    return json.dumps({"jsonrpc": "2.0", **fields})


@pytest.mark.parametrize("first_reply, discover_reply, failed", [
    ({"error": {"code": -32601, "message": "no"}}, {"result": {}}, None),
    (None, {"result": {}}, None),
    ({"error": {"code": -32601, "message": "no"}},
     {"error": {"code": -32601, "message": "no"}}, "INITIALIZE_ERROR"),
    ({"error": {"code": -32601, "message": "no"}}, None, "INITIALIZE_ERROR"),
    (None, None, "INITIALIZE_UNANSWERED"),
])
def test_later_discover_result_means_the_client_connected(
        tmp_path, capsys, first_reply, discover_reply, failed):
    lines = [rpc(id=1, method="initialize", params={})]
    if first_reply:
        lines.append(rpc(id=1, **first_reply))
    lines.append(rpc(id=2, method="server/discover", params={}))
    if discover_reply:
        lines.append(rpc(id=2, **discover_reply))
    status, out = run(tmp_path, capsys, "\n".join(lines))
    found = {c for c in codes(out) if c.startswith("INITIALIZE_")}
    assert found == ({failed} if failed else set())


def test_discover_before_a_failed_initialize_does_not_hide_it(tmp_path, capsys):
    lines = [rpc(id=1, method="server/discover", params={}), rpc(id=1, result={}),
             rpc(id=2, method="initialize", params={}),
             rpc(id=2, error={"code": 1, "message": "no"})]
    status, out = run(tmp_path, capsys, "\n".join(lines))
    assert status == 1 and "INITIALIZE_ERROR" in codes(out)


def discover(i=0, **reply):
    lines = [rpc(id=i, method="server/discover", params={})]
    if reply:
        lines.append(rpc(id=i, **reply))
    return lines


TRACE = "Traceback (most recent call last):"


@pytest.mark.parametrize("crashed", [
    [rpc(id=0, method="initialize", params={}), TRACE],
    discover() + [TRACE],
])
def test_discover_restart_is_split_from_a_crashed_run(tmp_path, capsys, crashed):
    text = "\n".join(crashed + discover(result={}))
    status, out = run(tmp_path, capsys, text)
    assert "STDIO_POLLUTION" in codes(out, 1) and not codes(out, 2)
    status, out = run(tmp_path, capsys, text, "--latest-session")
    assert status == 0 and "STDIO_POLLUTION" not in codes(out)


def test_initialize_reusing_a_discover_id_starts_a_new_session():
    lines = discover(result={}) + [rpc(id=0, method="initialize", params={})]
    assert len(split_sessions(parse_text("\n".join(lines)))) == 2


@pytest.mark.parametrize("lines", [
    discover(0, result={}) + discover(1, result={}),
    [rpc(id=0, method="ping"), rpc(id=0, result={})] + discover(0, result={}),
    [rpc(id=0, method="server/discover", params={}), rpc(id=0, result={}),
     rpc(id=0, method="sampling/createMessage", params={})] + discover(1, result={}),
])
def test_one_connection_is_not_split_by_discover(lines):
    assert len(split_sessions(parse_text("\n".join(lines)))) == 1

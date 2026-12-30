"""Parse captured MCP JSON-RPC traffic into a Session model.

Input is a line-oriented log: client MCP log channels, proxy dumps, or a
hand-saved .jsonl file. Lines may be bare JSON-RPC objects or log lines with
a JSON object embedded after a prefix (timestamps, channel tags). Lines with
no JSON object are kept as unparsed evidence - on a stdio transport they are
often the bug (a server printing to stdout corrupts the protocol stream).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

_REQUEST = "request"
_NOTIFICATION = "notification"
_RESPONSE = "response"
_UNPARSED = "unparsed"
_INVALID_ID = "invalid_id"
_TRUNCATED = "truncated"

_BRACE = re.compile(r"\{")

# Direction labels written by known clients, immediately before the message.
_SENDERS = (
    ("client", re.compile(r"(?:\bMessage from client:|\[editor -> server\])\s*\Z")),
    ("server", re.compile(r"(?:\bMessage from server:|\[server -> editor\])\s*\Z")),
)


# VS Code copies a server's stderr into its output channel under this label, so
# the line is not stdout and any JSON on it was never a protocol message.
_VSCODE_STDERR = re.compile(
    r"\s*(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} )?\[warning\] \[server stderr\]")


# Claude Desktop cuts the middle out of a long message in its own log.
_CUT = re.compile(r"\.\.\.\[\d+ chars truncated\]\.\.\.")
# What is left of a cut message still starts or ends with its envelope.
_ID = r'(\d+|"[^"\\]*")'
_HEAD_ID = re.compile(r'\{(?:"jsonrpc":"2\.0",)?(?:"method":"[^"\\]*",)?(?:"jsonrpc":"2\.0",)?"id":' + _ID + ",")
_TAIL_ID = re.compile(r'"jsonrpc":"2\.0","id":' + _ID + r"\}(?: \{ metadata: undefined \})?\Z")
_HEAD_CALL = re.compile(r'\{(?:"jsonrpc":"2\.0",(?:"id":' + _ID + r',)?)?"method":"tools/call","params":\{"name":"([^"\\]*)"')
_HEAD_METHOD = re.compile(r'\{(?:"jsonrpc":"2\.0",(?:"id":' + _ID + r',)?)?"method":"([^"\\]*)"')


def _cut_envelope(body: str):
    """(method, id) still readable in a cut message; None where it is not."""
    method = _HEAD_METHOD.match(body)
    found = _HEAD_ID.match(body) or _TAIL_ID.search(body)
    msg_id = None
    if found:
        msg_id = json.loads(found.group(1))
    return (method.group(2) if method else None), msg_id


def _cut_catalog(obj: Any) -> bool:
    """A cut message that still parses can have lost whole tools or capabilities."""
    result = obj.get("result") if isinstance(obj, dict) else None
    return isinstance(result, dict) and ("tools" in result or "capabilities" in result)


def _sender(prefix: str) -> Optional[str]:
    return next((side for side, label in _SENDERS if label.search(prefix)), None)


class _NonfiniteJSONConstant(ValueError):
    """Non-JSON numeric literals cannot supply protocol evidence."""


def _reject_constant(value):
    raise _NonfiniteJSONConstant


class _DuplicateMessageKey(ValueError):
    """Do not choose a winner from ambiguous JSON object members."""


def _unique_message_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateMessageKey
        obj[key] = value
    return obj


def _precise_number(value: str) -> Decimal:
    """Keep exact numeric IDs, including an invalid marker for extreme exponents."""
    try:
        return Decimal(value)
    except InvalidOperation:
        # json float parsing accepts exponents beyond Decimal's own range.
        # Only the decoded top-level ID is copied back, so unrelated values
        # cannot invalidate an otherwise usable ID. NaN is rejected below.
        return Decimal("NaN")



class WireNumber(float):
    """Float-compatible decoded value retaining the wire's exact decimal.

    Ordinary consumers retain the existing float API. Schema diagnostics and
    ID classification must use exact, not this object's rounded float value.
    """
    def __new__(cls, text):
        value = super().__new__(cls, text)
        value.exact = _precise_number(text)
        value.wire = text
        return value

    def __repr__(self):
        return self.wire

    def __str__(self):
        return self.wire


def _classify(obj: Any):
    """Return (kind, method, msg_id) for a parsed JSON value."""
    if not isinstance(obj, dict):
        return _UNPARSED, None, None
    if "jsonrpc" in obj and obj["jsonrpc"] != "2.0":
        return "invalid_rpc_version", None, None
    method = obj.get("method")
    if "method" in obj and not isinstance(method, str):
        # A present null method is not an absent method/response envelope.
        # Retain malformed evidence without pairing or catalog projection.
        return "invalid_method", None, None
    identifier = obj.get("id")
    if isinstance(identifier, WireNumber):
        identifier = identifier.exact
    # JSON numbers with an integral value (1.0 or 1e0) are integer IDs too.
    if (isinstance(identifier, Decimal) and identifier.is_finite()
            and identifier.adjusted() < 4300
            and identifier == identifier.to_integral_value()):
        identifier = int(identifier)
    if "id" in obj and type(identifier) not in (str, int):
        # Null-ID errors can report a malformed request whose ID was unreadable.
        # Keep that protocol exception unpaired, not a valid request/response.
        if obj["id"] is None and method is None and isinstance(obj.get("error"), dict):
            return _UNPARSED, None, None
        if method is not None or "result" in obj or "error" in obj:
            return _INVALID_ID, method, obj["id"]
    has_id = "id" in obj and obj.get("id") is not None
    if method is not None and has_id:
        return _REQUEST, method, identifier
    if method is not None:
        return _NOTIFICATION, method, None
    if has_id and ("result" in obj or "error" in obj):
        return _RESPONSE, None, identifier
    return _UNPARSED, None, None


@dataclass
class Message:
    line_no: int
    raw: str
    obj: Optional[Any]
    kind: str
    method: Optional[str] = None
    msg_id: Optional[Any] = None
    extracted: bool = False  # JSON was embedded inside a larger log line
    sender: Optional[str] = None  # "client"/"server" when every exchange is labelled
    cut: bool = False  # parsed, but the client's log left out part of it

    @property
    def from_server_request(self) -> bool:
        """A server's own request, or the client's reply to one."""
        asks = self.kind == _REQUEST or (self.kind == _TRUNCATED and self.method is not None)
        return self.sender == ("server" if asks else "client")

    @property
    def key(self):
        """Pairing identity. Each side numbers its own requests separately."""
        return (type(self.msg_id), self.msg_id, self.from_server_request)

    def usable_response(self) -> bool:
        """A result or object-valued error, never both. Not full RPC validation."""
        return (self.kind == _RESPONSE and isinstance(self.obj, dict)
                and (("result" in self.obj and "error" not in self.obj)
                     or ("result" not in self.obj
                         and isinstance(self.obj.get("error"), dict))))

    def error(self) -> Optional[Dict[str, Any]]:
        if self.usable_response():
            err = self.obj.get("error")
            if isinstance(err, dict):
                return err
        return None

    def result(self) -> Optional[Any]:
        if self.usable_response():
            return self.obj.get("result")
        return None


@dataclass
class Session:
    messages: List[Message] = field(default_factory=list)

    @property
    def parsed(self) -> List[Message]:
        return [m for m in self.messages if m.kind not in (_UNPARSED, _INVALID_ID, _TRUNCATED, "duplicate_json_key", "invalid_method", "invalid_rpc_version", "nonfinite_json_constant")]

    @property
    def unparsed(self) -> List[Message]:
        return [m for m in self.messages if m.kind == _UNPARSED]

    def requests(self, method: Optional[str] = None) -> List[Message]:
        out = []
        for m in self.parsed:
            if m.kind == _REQUEST and (method is None or m.method == method):
                out.append(m)
        return out

    def notifications(self, method: Optional[str] = None) -> List[Message]:
        out = []
        for m in self.parsed:
            if m.kind == _NOTIFICATION and (method is None or m.method == method):
                out.append(m)
        return out

    def response_pairs(self) -> Dict[int, Message]:
        """Build chronological response ownership keyed by request object identity."""
        pending = {}
        ambiguous = set()
        pairs = {}
        for m in self.messages:
            if m.kind not in (_REQUEST, _RESPONSE):
                continue
            key = m.key
            if m.kind == _REQUEST:
                if key in pending:
                    ambiguous.add(key)
                pending[key] = m
            elif key not in ambiguous:
                owner = pending.pop(key, None)
                if owner is not None:
                    pairs[id(owner)] = m
        return pairs

    def response_for(self, request: Message) -> Optional[Message]:
        """Return the chronologically owned response without retaining stale state."""
        if request.kind != _REQUEST or type(request.msg_id) not in (str, int):
            return None
        return self.response_pairs().get(id(request))

    def cut_messages(self) -> List[Message]:
        """Messages too cut to read."""
        return [m for m in self.messages if m.kind == _TRUNCATED]

    def cut_reply_to(self, request: Message) -> bool:
        """Whether a reply too cut to read may be the answer to this request."""
        return any(
            m.method is None and m.line_no > request.line_no
            and m.sender in (None, "server")
            and (m.msg_id is None or (type(m.msg_id), m.msg_id) == (type(request.msg_id), request.msg_id))
            for m in self.cut_messages())

    def orphan_responses(self) -> List[Message]:
        """Responses whose id no earlier request claims."""
        seen = set()
        orphans = []
        for m in self.messages:
            if m.kind == _REQUEST or (m.kind == _TRUNCATED and m.method is not None):
                seen.add((m.msg_id, m.from_server_request))
            elif m.kind == _RESPONSE and (m.msg_id, m.from_server_request) not in seen:
                orphans.append(m)
        return orphans

    def tools_by_name(self, before_line: Optional[int] = None) -> Dict[str, Dict[str, Any]]:
        """Tool name -> unambiguous inputSchema from linked list pages."""
        return self._catalog_state(before_line)[0]

    def _catalog_state(self, before_line: Optional[int] = None):
        """Catalog plus observed cross-page name collisions for diagnostics."""
        tools: Dict[str, Dict[str, Any]] = {}
        visible = [m for m in self.messages
                   if before_line is None or m.line_no < before_line]
        # Untagged bidirectional captures cannot disambiguate reused IDs.
        # Do not guess which request owns a schema, even across methods.
        requests: Dict[Any, List[Message]] = {}
        for m in visible:
            if m.kind == _REQUEST:
                requests.setdefault(m.key, []).append(m)
        consumed = set()
        last_list_change_line = 0
        # Only the next cursor from an accepted page can extend this catalog.
        # Retain its advertisement line: a speculative earlier request cannot
        # borrow a cursor that appears later in the capture.
        next_page = None
        catalog_names = set()
        ambiguous_names = set()
        page_collisions = []
        for m in visible:
            if ((m.kind == _NOTIFICATION and m.method == "notifications/tools/list_changed")
                    or (m.kind == _REQUEST and m.method == "initialize")):
                # Neither a changed list nor a new initialization attempt
                # establishes that old definitions/cursors are still current.
                # Require a fresh listing, even if initialization fails.
                tools.clear()
                catalog_names.clear()
                ambiguous_names.clear()
                next_page = None
                last_list_change_line = m.line_no
            if (m.kind == _TRUNCATED and m.method is None
                    and any(r.method == "tools/list" for r in
                            requests.get((type(m.msg_id), m.msg_id, False), []))):
                # The newest listing cannot be read, so older pages are not current.
                tools.clear()
                catalog_names.clear()
                ambiguous_names.clear()
                next_page = None
            if m.kind != _RESPONSE:
                continue
            key = m.key
            matches = requests.get(key, [])
            if len(matches) != 1 or matches[0].line_no >= m.line_no:
                continue
            if key in consumed:
                continue
            consumed.add(key)
            if (matches[0].method != "tools/list" or m.error() is not None
                    or matches[0].line_no < last_list_change_line):
                continue
            result = m.result()
            if isinstance(result, dict) and isinstance(result.get("tools"), list):
                params = matches[0].obj.get("params", {})
                if not isinstance(params, dict):
                    continue
                if "cursor" in params:
                    cursor = params["cursor"]
                    if (not isinstance(cursor, str) or next_page is None
                            or cursor != next_page[0]
                            or matches[0].line_no <= next_page[1]):
                        continue
                else:
                    # A successful first page starts a new observed listing.
                    # Keep linked pagination pages, not tools omitted on refresh.
                    tools.clear()
                    catalog_names.clear()
                    ambiguous_names.clear()
                cursor = result.get("nextCursor")
                next_page = (cursor, m.line_no) if isinstance(cursor, str) else None
                seen_names = set()
                duplicate_names = set()
                for tool in result["tools"]:
                    if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                        name = tool["name"]
                        if name in seen_names:
                            duplicate_names.add(name)
                        seen_names.add(name)
                collisions = seen_names & catalog_names
                if collisions:
                    page_collisions.append((m, len(collisions)))
                catalog_names.update(seen_names)
                ambiguous_names.update(duplicate_names | collisions)
                # Repeated names within or across linked pages give no basis for
                # choosing a schema. Do not retain an older schema as current.
                for name in ambiguous_names:
                    tools.pop(name, None)
                for t in result["tools"]:
                    if (isinstance(t, dict) and isinstance(t.get("name"), str)
                            and t["name"] not in ambiguous_names):
                        schema = t.get("inputSchema")
                        tools[t["name"]] = schema if isinstance(schema, dict) else {}
        return tools, page_collisions

    def has_modern_markers(self) -> bool:
        """True if any message carries 2026-era protocol markers."""
        for m in self.parsed:
            if m.method == "server/discover":
                return True
            if isinstance(m.obj, dict):
                meta = None
                params = m.obj.get("params")
                if isinstance(params, dict) and isinstance(params.get("_meta"), dict):
                    meta = params["_meta"]
                elif isinstance(m.obj.get("_meta"), dict):
                    meta = m.obj["_meta"]
                if meta and "protocolVersion" in meta:
                    return True
        return False


# A server numbers its own requests separately, so they cannot show id reuse.
_SERVER_REQUESTS = {"ping", "sampling/createmessage", "roots/list", "elicitation/create"}


def split_sessions(session: Session) -> List[Session]:
    """Split a capture where the client opened a new connection.

    Client logs are appended to across restarts, so one file can hold many
    connections that each reuse the same request ids. A new one starts at an
    initialize or server/discover request that reuses an id the current one
    already used, or at an initialize when the current one already has a
    successful initialize, or has other requests or responses but no opening
    at all. A retry with a new id after a failed initialize, and initialize
    after server/discover with a new id, stay together.
    """
    segments: List[List[Message]] = [[]]
    ids, init_ids, opened, answered, discovered, traffic = set(), set(), False, False, False, False
    for m in session.messages:
        if m.kind == _REQUEST:
            key = m.key
            initialize = m.method == "initialize"
            discover = m.method == "server/discover"
            if ((initialize or discover) and key in ids) or (initialize and (
                    answered or (traffic and not opened and not discovered))):
                segments.append([])
                ids, init_ids = set(), set()
                answered, discovered, traffic = False, False, False
            if not (isinstance(m.method, str) and m.method.lower() in _SERVER_REQUESTS):
                ids.add(key)
            if initialize:
                init_ids.add(key)
                opened = True
            elif discover:
                discovered = True
        elif (m.kind == _RESPONSE and m.key in init_ids
              and m.usable_response() and m.error() is None):
            answered = True
        traffic = traffic or m.kind in (_REQUEST, _RESPONSE)
        segments[-1].append(m)
    return [Session(messages=messages) for messages in segments]


def parse_text(text: str) -> Session:
    session = Session()
    decoder = json.JSONDecoder(object_pairs_hook=_unique_message_object, parse_float=WireNumber, parse_constant=_reject_constant)
    # JSON Lines records end at LF; remove a CR only when it precedes LF.
    # str.splitlines also splits valid Unicode characters inside JSON strings,
    # silently destroying a tool description, argument, or request identifier.
    records = text.split("\n")
    for line_no, raw_line in enumerate(records, start=1):
        if line_no < len(records) and raw_line.endswith("\r"):
            raw_line = raw_line[:-1]
        line = raw_line.strip()
        if not line:
            continue
        if _VSCODE_STDERR.match(line):
            session.messages.append(Message(line_no, raw_line, None, _UNPARSED))
            continue
        obj = None
        extracted = False
        sender = None
        duplicate_keys = False
        nonfinite_constant = False
        try:
            obj = json.loads(line, object_pairs_hook=_unique_message_object, parse_float=WireNumber, parse_constant=_reject_constant)
        except json.JSONDecodeError:
            for match in _BRACE.finditer(line):
                try:
                    obj, _end = decoder.raw_decode(line[match.start():])
                    extracted = True
                    sender = _sender(line[:match.start()])
                    break
                except json.JSONDecodeError:
                    # The first object candidate is malformed. Searching later
                    # braces can reinterpret its nested data as protocol traffic.
                    break
                except _NonfiniteJSONConstant:
                    nonfinite_constant = True
                    break
                except _DuplicateMessageKey:
                    duplicate_keys = True
                    break
                except (ValueError, RecursionError):
                    # Decoder resource limits are not framing errors. Do not
                    # search deeper and invent traffic from a nested object.
                    break
        except _NonfiniteJSONConstant:
            nonfinite_constant = True
        except _DuplicateMessageKey:
            duplicate_keys = True
        except (ValueError, RecursionError):
            # The runtime may bound integer decoding or nesting depth. Preserve the
            # original line as unparsed instead of aborting the whole capture.
            pass
        cut = bool(_CUT.search(line))
        if cut and (obj is None or (extracted and _cut_catalog(obj))):
            brace = line.find("{")
            prefix_sender = _sender(line[:brace]) if brace >= 0 else None
            if prefix_sender:
                method, msg_id = _cut_envelope(line[brace:])
                call = _HEAD_CALL.match(line[brace:])
                if call and prefix_sender == "client" and msg_id is not None:
                    # Only the arguments are lost. Keep the call, so an error
                    # reply to it is still reported.
                    session.messages.append(Message(
                        line_no, raw_line,
                        {"jsonrpc": "2.0", "id": msg_id, "method": method,
                         "params": {"name": call.group(2)}},
                        _REQUEST, method, msg_id, True, prefix_sender, True))
                    continue
                session.messages.append(Message(
                    line_no, raw_line, None, _TRUNCATED, method, msg_id, True, prefix_sender))
                continue
        if nonfinite_constant:
            session.messages.append(Message(line_no, raw_line, None, "nonfinite_json_constant"))
            continue
        if duplicate_keys:
            session.messages.append(Message(line_no, raw_line, None, "duplicate_json_key"))
            continue
        if obj is None:
            session.messages.append(Message(line_no, raw_line, None, _UNPARSED))
            continue
        kind, method, msg_id = _classify(obj)
        if kind == _UNPARSED:
            session.messages.append(Message(line_no, raw_line, None, _UNPARSED))
        else:
            session.messages.append(
                Message(line_no, raw_line, obj, kind, method, msg_id, extracted, sender,
                        cut and sender is not None)
            )
    # A partly labelled capture cannot tell a request's side from its reply's.
    exchanges = [m for m in session.messages if m.kind in (_REQUEST, _RESPONSE)]
    if not all(m.sender for m in exchanges):
        for m in session.messages:
            m.sender = None
    return session


def parse_file(path: str) -> Session:
    with open(path, "r", encoding="utf-8") as fh:
        return parse_text(fh.read())

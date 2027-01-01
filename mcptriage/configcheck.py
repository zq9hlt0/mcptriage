"""Static checks on MCP client config files.

Covers the shape shared by Claude Desktop / Claude Code ("mcpServers") and
VS Code ("servers"). Deliberately light: deep client-specific quirks (Windows
npx shims, GUI PATH differences) are the territory of dedicated client-side
checkers. mcptriage keeps config checks to what generalizes, and spends its
depth on transcript diagnosis.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
from typing import Any, Dict, List, Optional, Tuple

from .rules import Finding, HIGH, LOW, MEDIUM
from .transcript import _NonfiniteJSONConstant, _reject_constant

_ENV_REF = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
# Claude Code's own form. "${VAR:-default}" does not match: it always has a value.
_PLAIN_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# The files Claude Code reads servers from. Claude Desktop does not expand "${VAR}",
# and other clients keep their configs under other names.
_CLAUDE_CODE_FILES = (".mcp.json", ".claude.json")


class _DuplicateConfigKey(ValueError):
    """A repeated JSON key makes the config ambiguous; never retain its text."""


def _unique_config_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateConfigKey
        obj[key] = value
    return obj


def _servers_from(obj: Any) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    if not isinstance(obj, dict):
        return None, None
    for key in ("mcpServers", "servers"):
        servers = obj.get(key)
        if isinstance(servers, dict):
            return key, servers
    return None, None


# Strings come first, so that nothing inside one is taken for a comment.
_JSONC_COMMENT = re.compile(
    r'("(?:\\.|[^"\\\n])*"?)|//[^\n]*|/\*(?:[^*]|\*(?!/))*(\*/)?')
_JSONC_COMMA = re.compile(r'("(?:\\.|[^"\\\n])*"?)|,(?=\s*[\]}])')


def _strip_jsonc(text: str) -> str:
    """Blank comments and trailing commas, keeping every line and column."""
    def comment(m):
        if m.group(1) or (m.group().startswith("/*") and not m.group(2)):
            return m.group()  # a string, or a comment that never closes
        return re.sub(r"[^\n]", " ", m.group())

    text = _JSONC_COMMENT.sub(comment, text)

    def comma(m):
        if m.group(1):
            return m.group()
        at = m.start() - 1
        while at >= 0 and text[at] in " \t\r\n":
            at -= 1
        # "[,]" has no value for the comma to trail
        return "," if at < 0 or text[at] in "[{,:" else " "

    return _JSONC_COMMA.sub(comma, text)


def _in_vscode_folder(path: str) -> bool:
    return path != "<config>" and os.path.basename(os.path.dirname(os.path.abspath(path))) == ".vscode"


def _decode(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_unique_config_object, parse_constant=_reject_constant)


def _load_config(text: str, path: str) -> Any:
    """Strict JSON, except that VS Code reads its "servers" format as JSONC."""
    try:
        return _decode(text)
    except json.JSONDecodeError as strict:
        relaxed = _strip_jsonc(text)
        if relaxed == text:
            raise
        vscode = _in_vscode_folder(path) or (
            re.search(r'"servers"\s*:', relaxed) is not None and '"mcpServers"' not in relaxed)
        try:
            obj = _decode(relaxed)
        except (ValueError, RecursionError):
            if vscode:
                raise  # the error that is left once comments are allowed
            raise strict
        if _servers_from(obj)[0] != "servers":
            raise strict
        return obj


def check_config_text(text: str, path: str = "<config>") -> List[Finding]:
    findings: List[Finding] = []
    try:
        obj = _load_config(text, path)
    except json.JSONDecodeError as exc:
        return [Finding(
            "CFG_JSON_ERROR", HIGH,
            "config is not valid JSON: %s" % exc.msg,
            "%s:%d:%d" % (path, exc.lineno, exc.colno),
            "The client silently ignores a config it cannot parse; the server simply "
            "never appears.",
            "Fix the JSON syntax at the reported position (common causes: trailing "
            "commas, unquoted backslashes in Windows paths).",
        )]
    except _NonfiniteJSONConstant:
        return [Finding(
            "CFG_NONFINITE_JSON_CONSTANT", HIGH,
            "config contains a non-JSON numeric literal",
            path,
            "Bare NaN, Infinity and -Infinity are not JSON numbers. No server "
            "entries were checked, and names and values are not echoed.",
            "Fix the serializer or config to emit valid JSON values, then check again.",
        )]
    except _DuplicateConfigKey:
        return [Finding(
            "CFG_JSON_DUPLICATE_KEY", HIGH,
            "config contains repeated JSON object keys",
            path,
            "Different parsers can select different values for a repeated key. "
            "Checking only one value could hide a server or launch setting, "
            "so no server entries were checked.",
            "Remove repeated keys, retaining the intended settings explicitly, "
            "then run the check again. Repeated names and values are not echoed.",
        )]
    except (ValueError, RecursionError):
        return [Finding(
            "CFG_JSON_LIMIT", HIGH,
            "config JSON exceeds the runtime decoder's supported limits",
            path,
            "The Python runtime could not decode this config because of an integer "
            "conversion or nesting limit. This is not proof that its JSON syntax "
            "is invalid, and no server entries could be checked.",
            "Reduce extreme integer literals or nesting, check that this is the "
            "intended client config, and run the check again. No values are coerced.",
        )]
    key, servers = _servers_from(obj)
    if servers is None:
        return [Finding(
            "CFG_NO_SERVERS", HIGH,
            "no 'mcpServers' (or 'servers') object found",
            path,
            "Without a servers map the client has nothing to launch.",
            "Add an 'mcpServers' object naming each server and its command or url.",
        )]
    if not servers:
        findings.append(Finding(
            "CFG_NO_SERVERS", HIGH,
            "'%s' is present but empty" % key,
            path,
            "An empty servers map means no servers are configured.",
            "Add at least one server entry.",
        ))
        return findings
    base_dir = os.path.dirname(os.path.abspath(path)) if path != "<config>" else os.getcwd()
    for name, spec in servers.items():
        if not isinstance(spec, dict):
            findings.append(Finding(
                "CFG_SHAPE", HIGH,
                "server '%s' is not an object" % name,
                "%s: '%s'" % (path, name),
                "Each server entry must be an object with a command or a url.",
                "Give the entry a 'command' (stdio) or 'url' (remote) plus its fields.",
            ))
            continue
        findings.extend(_check_server(name, spec, path, base_dir, config_format=key))
    return findings


def _check_server(name: str, spec: Dict[str, Any], path: str, base_dir: str,
                  config_format: str = "mcpServers") -> List[Finding]:
    findings: List[Finding] = []
    # Validate field shapes independently of truthiness. Never echo malformed
    # values, which may contain credentials, or use them as endpoint evidence.
    bad_fields = []
    for field in ("command", "url", "envFile", "type"):
        if field in spec and not isinstance(spec[field], str):
            bad_fields.append(field)
    if "args" in spec and (not isinstance(spec["args"], list)
                           or not all(isinstance(arg, str) for arg in spec["args"])):
        bad_fields.append("args")
    # VS Code's top-level servers format explicitly supports numeric values
    # and null environment values. Do not apply this wider contract merely
    # because an ignored servers map is also present. Portable mcpServers
    # keeps the existing string-only check. Booleans are not JSON numbers.
    def valid_env_value(value):
        return (isinstance(value, str) or (config_format == "servers" and
                (value is None or type(value) is int
                 or (type(value) is float and math.isfinite(value)))))

    if "env" in spec and (not isinstance(spec["env"], dict)
                          or not all(valid_env_value(value) for value in spec["env"].values())):
        bad_fields.append("env")
    env_contract = ("strings, finite numbers or null" if config_format == "servers"
                    else "string values")
    for field in bad_fields:
        findings.append(Finding(
            "CFG_SHAPE", HIGH if field in ("command", "url") else MEDIUM,
            "server '%s' %s has an unusable field type" % (name, field),
            "%s: '%s' field '%s'" % (path, name, field),
            "command, url, envFile and type must be strings; args must contain only "
            "strings; env must map variable names to " + env_contract + ". "
            "The malformed value is not used as launch or endpoint evidence.",
            "Check the client's config format and fix the field's JSON type "
            "without converting secret values into diagnostic text.",
        ))
    command = spec.get("command") if isinstance(spec.get("command"), str) else None
    url = spec.get("url") if isinstance(spec.get("url"), str) else None
    stype = spec.get("type") if isinstance(spec.get("type"), str) else None
    if command and url:
        findings.append(Finding(
            "CFG_SHAPE", MEDIUM,
            "server '%s' sets both 'command' and 'url'" % name,
            "%s: '%s'" % (path, name),
            "A server is either a local stdio command or a remote endpoint, not both; "
            "clients pick one and the other silently does nothing.",
            "Remove the field that does not apply.",
        ))
    if not command and not url:
        findings.append(Finding(
            "CFG_SHAPE", HIGH,
            "server '%s' has neither 'command' nor 'url'" % name,
            "%s: '%s'" % (path, name),
            "The client cannot launch or reach this server.",
            "Add 'command' with args for a local server, or 'url' for a remote one.",
        ))
    if stype and stype not in ("stdio", "sse", "http", "streamable-http"):
        findings.append(Finding(
            "CFG_SHAPE", LOW,
            "server '%s' has unrecognized type %r" % (name, stype),
            "%s: '%s'" % (path, name),
            "Clients ignore or misroute unknown transport types.",
            "Use 'stdio', 'sse', or 'http' (client spellings vary; check its docs).",
        ))
    # The selected VS Code format declares which endpoint field is required.
    # A URL cannot stand in for a stdio command, nor a command for HTTP/SSE.
    # Keep portable maps and absent/unknown type spellings on their existing
    # path: clients have different inference rules and transport aliases.
    if config_format == "servers" and stype in ("stdio", "http", "sse"):
        required = "command" if stype == "stdio" else "url"
        endpoint = command if required == "command" else url
        if not endpoint or not endpoint.strip():
            findings.append(Finding(
                "CFG_TRANSPORT_REQUIRED", HIGH,
                "server '%s' transport '%s' requires a nonempty '%s'"
                % (name, stype, required),
                "%s: '%s' field '%s'" % (path, name, required),
                "The selected VS Code transport needs its own launch or endpoint "
                "field. A field for a different transport does not satisfy it. "
                "Endpoint values are not echoed in this finding.",
                "Supply a nonempty string for the required field, or correct the "
                "declared transport to match the intended server.",
            ))
    if isinstance(command, str) and command:
        # VS Code starts a server in the workspace folder, or the home folder for
        # a config outside a workspace, reads a relative cwd from there, and
        # expands "~". Other clients are not known to do either.
        vscode = config_format == "servers"
        default = None
        if vscode:
            command = os.path.expanduser(command) if command.startswith("~") else command
            default = (os.path.dirname(base_dir) if _in_vscode_folder(path)
                       else os.path.expanduser("~"))
        folder = default
        cwd = spec.get("cwd")
        if isinstance(cwd, str) and cwd:
            # Where another client reads a relative cwd from is not known.
            if "${" in cwd or not (vscode or os.path.isabs(cwd)):
                folder = _CLIENT_FILLED
            else:
                expanded = os.path.expanduser(cwd) if vscode and cwd.startswith("~") else cwd
                folder = os.path.join(default or base_dir, expanded)
                if not os.path.isdir(folder):
                    findings.append(Finding(
                        "CFG_CWD_MISSING", HIGH,
                        "server '%s' cwd %r is not a folder on this machine" % (name, cwd),
                        "%s: '%s'" % (path, name),
                        "The client cannot start a server in a folder that does not exist.",
                        "Create the folder or fix the path.",
                    ))
                    folder = _CLIENT_FILLED  # nothing to resolve the command against
        findings.extend(_check_command(name, command, path, folder))
    for where, value in _interpolated_values(spec):
        for ref in _ENV_REF.findall(value):
            if ref not in os.environ:
                findings.append(Finding(
                    "CFG_ENV_UNSET", MEDIUM,
                    "server '%s' %s references ${env:%s}, which is not set"
                    % (name, where, ref),
                    "%s: '%s'" % (path, name),
                    "Clients interpolate ${env:VAR} from their own environment; "
                    "a GUI app launched from a desktop icon often has a smaller "
                    "environment than a terminal, so the variable resolves empty.",
                    "Set the variable for the client app's environment, or "
                    "inline the value (watch secrets) in the config.",
                ))
    if config_format == "mcpServers" and os.path.basename(path) in _CLAUDE_CODE_FILES:
        findings.extend(_check_plain_refs(name, spec, path, base_dir))
    env_file = spec.get("envFile")
    # "${workspaceFolder}" and friends are filled in by the client, so the path
    # cannot be checked from here.
    if isinstance(env_file, str) and "${" not in env_file:
        candidate = env_file
        if not os.path.isabs(candidate):
            candidate = os.path.join(base_dir, candidate)
        if not os.path.exists(candidate):
            findings.append(Finding(
                "CFG_ENVFILE_MISSING", MEDIUM,
                "server '%s' envFile %r does not exist" % (name, env_file),
                "%s: '%s'" % (path, name),
                "A missing envFile leaves the server without credentials it expects; "
                "failures then appear inside the server, far from the cause.",
                "Create the file or fix the path (relative paths resolve against the "
                "config file's folder).",
            ))
    return findings


def _check_plain_refs(name: str, spec: Dict[str, Any], path: str, base_dir: str) -> List[Finding]:
    """Unset "${VAR}" references that Claude Code would leave as written."""
    filled = {"CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA"}  # set for plugin configs
    if os.path.isdir(os.path.join(base_dir, ".claude-plugin")):
        filled.add("CLAUDE_PROJECT_DIR")  # substituted in a plugin, not in a project
    findings = []
    for where, value in _interpolated_values(spec):
        if where in ("cwd", "envFile"):
            continue  # Claude Code does not document expansion there
        for ref in dict.fromkeys(_PLAIN_REF.findall(value)):
            if ref in filled or ref in os.environ:
                continue
            findings.append(Finding(
                "CFG_ENV_UNSET", MEDIUM,
                "server '%s' %s references ${%s}, which is not set" % (name, where, ref),
                "%s: '%s'" % (path, name),
                "Claude Code warns and still loads the server with the ${VAR} text "
                "unexpanded (some credential variables in a url or header read as "
                "empty instead). This check uses the environment mcptriage runs in.",
                "Set the variable where Claude Code starts, or write ${VAR:-default}.",
            ))
    return findings


def _interpolated_values(spec: Dict[str, Any]):
    """(where, text) for each string a client may expand. The text itself is
    never reported, since it can hold credentials."""
    for field in ("command", "url", "cwd", "envFile"):
        if isinstance(spec.get(field), str):
            yield field, spec[field]
    args = spec.get("args")
    for index, value in enumerate(args if isinstance(args, list) else []):
        if isinstance(value, str):
            yield "args[%d]" % index, value
    for field in ("env", "headers"):
        values = spec.get(field)
        for key, value in (values.items() if isinstance(values, dict) else []):
            if isinstance(value, str):
                yield "%s '%s'" % (field, key), value


_CLIENT_FILLED = object()  # the server's folder cannot be known here


def _check_command(name: str, command: str, path: str, folder: Any = None) -> List[Finding]:
    if "${" in command:
        return []  # filled in by the client
    if os.sep in command or "/" in command or "\\" in command:
        if not os.path.isabs(command):
            if folder is _CLIENT_FILLED:
                return []
            target = os.path.join(folder, command) if folder else command
        else:
            target = command
        if not os.path.exists(target):
            return [Finding(
                "CFG_COMMAND_MISSING", HIGH,
                "server '%s' command path %r does not exist" % (name, command),
                "%s: '%s'" % (path, name),
                "The client cannot start a command whose path does not resolve.",
                "Fix the path or use a command available on PATH.",
            )]
        return []
    if shutil.which(command) is None:
        return [Finding(
            "CFG_COMMAND_MISSING", MEDIUM,
            "server '%s' command %r is not on this machine's PATH" % (name, command),
            "%s: '%s'" % (path, name),
            "The command is missing here. Note GUI clients use their own PATH, which "
            "may differ from this shell's.",
            "Install the command or use an absolute path; verify the client app's "
            "PATH, not just the terminal's.",
        )]
    return []


def check_config_file(path: str) -> List[Finding]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except UnicodeDecodeError:
        return [Finding(
            "CFG_UTF8_ERROR", HIGH,
            "config file is not valid UTF-8",
            path,
            "The file cannot be decoded as UTF-8. Replacing invalid bytes could "
            "change server names, commands or endpoints, so no server entries "
            "were checked. File contents are not echoed.",
            "Save the intended config as UTF-8 without lossy replacement, "
            "then run the check again.",
        )]
    return check_config_text(text, path)

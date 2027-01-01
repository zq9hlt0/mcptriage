# Changelog

## Unreleased

- `check-config` reports unset `${VAR}` references with no `:-default` in `.mcp.json` and `.claude.json`, the form Claude Code expands. It reported no problems before.

## 0.2.0

Changes since December 26, 2026.

Config checks (`check-config`):

- Report unset `${env:VAR}` references in `command`, `args`, `cwd`, `url`, `headers` and `envFile`, not only in `env`.
- Do not check whether a `command`, `cwd` or `envFile` path containing `${...}` exists, since the client fills it in.
- Accept comments and trailing commas (JSONC) in VS Code `servers` configs. `mcpServers` configs must still be strict JSON.
- Check a relative command path from the server's absolute `cwd`, and report a `cwd` that is not a folder as `CFG_CWD_MISSING` (high severity, so the exit code is 1).
- For VS Code configs, also expand `~` in `command` and `cwd`, resolve a relative `cwd`, and start from the folder VS Code would use when there is no `cwd`. A relative `cwd` in other configs is not checked.

Transcript checks (`diagnose`):

- Diagnose each connection in a log that spans restarts, with `--latest-session` to check only the last one.
- Report an `initialize` that was refused or never answered, unless a later `server/discover` succeeds.
- When every request and response line is labelled with its direction, pair each side's request ids separately.
- Do not report VS Code's own log lines or copied server stderr as stdout pollution.
- Report Claude Desktop messages cut short by the log as `LOG_TRUNCATED` instead of treating them as noise or a missing reply.

Both commands:

- Exit with status 2 when the report cannot be written (full disk, closed pipe).

## 0.1.0

First version number. No changelog was kept for it.

"""Render findings as text or JSON."""

from __future__ import annotations

import json
from typing import List, Optional, Tuple

from .rules import Finding, redact

_LABEL = {"high": "HIGH", "medium": "MED ", "low": "LOW "}


def _session_lines(findings: List[Finding], sessions: List[Tuple[int, int]]) -> List[str]:
    lines = []
    latest = sessions[-1][0]
    if len(sessions) == 1:
        lines.append("analyzed only the latest of %d sessions" % latest)
    else:
        lines.append("%d sessions in this capture, each analyzed on its own (newest first)" % latest)
    for number, start in reversed(sessions):
        count = sum(f.session == number for f in findings)
        lines.append("  session %d%s from line %d: %s" % (
            number, " (latest)" if number == latest else "", start,
            "%d finding(s)" % count if count else "no problems found"))
    return lines


def render_text(findings: List[Finding], source: str,
                sessions: Optional[List[Tuple[int, int]]] = None) -> str:
    lines = []
    if not findings and not sessions:
        return "mcptriage: no problems found in %s" % redact(source)
    lines.append("mcptriage: %d finding(s) in %s" % (len(findings), redact(source)))
    if sessions:
        lines += _session_lines(findings, sessions)
    current = None
    for f in findings:
        lines.append("")
        if f.session is not None and f.session != current:
            current = f.session
            lines += ["== session %d ==" % current, ""]
        elif f.session is None and current is not None:
            current = None
            lines += ["== client config ==", ""]
        lines.append("[%s] %s: %s" % (_LABEL.get(f.severity, "?"), f.code, redact(f.title)))
        lines.append("  evidence: %s" % redact(f.evidence))
        lines.append("  why: %s" % redact(f.why))
        lines.append("  fix: %s" % redact(f.fix))
    return "\n".join(lines)


def render_json(findings: List[Finding], source: str,
                sessions: Optional[List[Tuple[int, int]]] = None) -> str:
    payload = {
        "source": redact(source),
        "finding_count": len(findings),
        "findings": [
            {
                "code": f.code,
                "severity": f.severity,
                "title": redact(f.title),
                "evidence": redact(f.evidence),
                "why": redact(f.why),
                "fix": redact(f.fix),
                **({} if f.session is None else {"session": f.session}),
            }
            for f in findings
        ],
    }
    if sessions:
        payload["sessions"] = [
            {"session": number, "start_line": start,
             "finding_count": sum(f.session == number for f in findings)}
            for number, start in sessions
        ]
    return json.dumps(payload, indent=2)

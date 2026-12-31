import json
import subprocess
import sys
from pathlib import Path

import pytest

from mcptriage.configcheck import check_config_text

ROOT = Path(__file__).resolve().parents[1]


def findings(spec):
    return check_config_text(json.dumps({"servers": {"s": spec}}))


def test_unset_variable_is_found_in_every_expanded_field(monkeypatch):
    monkeypatch.delenv("MCPTRIAGE_UNSET", raising=False)
    ref = "${env:MCPTRIAGE_UNSET}"
    found = findings({
        "command": "python", "args": ["-m", "x", "--key=" + ref],
        "env": {"K": ref}, "headers": {"Authorization": "Bearer " + ref},
        "cwd": ref + "/work",
    })
    where = sorted(f.title.split(" references ")[0] for f in found)
    assert where == ["server 's' args[2]", "server 's' cwd", "server 's' env 'K'",
                     "server 's' headers 'Authorization'"]
    assert [f.code for f in findings({"url": "https://h/" + ref})] == ["CFG_ENV_UNSET"]


def test_client_variables_in_paths_are_not_reported_missing():
    assert findings({"command": "${workspaceFolder}/.venv/bin/python",
                     "envFile": "${workspaceFolder}/.env"}) == []


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_report_that_cannot_be_written_exits_2():
    with open("/dev/full", "w") as full:
        run = subprocess.run(
            [sys.executable, "-m", "mcptriage", "diagnose", "examples/healthy.jsonl"],
            cwd=ROOT, stdout=full, stderr=subprocess.PIPE)
    assert run.returncode == 2
    assert b"Exception ignored" not in run.stderr

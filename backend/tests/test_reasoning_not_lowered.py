"""No request asks a model to reason less than it would by default.

Lowering a model's reasoning trades answer quality for speed, so it is a
user's decision, not a default in code. This scans the backend for the request
fields providers use to lower or switch off reasoning.
"""

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "investos"
LOWERING_FIELDS = re.compile(
    r"reasoning_effort|enable_thinking|thinking_budget|no_think|[\"']think[\"']\s*:"
)


def test_no_request_lowers_reasoning():
    found = [
        f"{path.relative_to(BACKEND.parent)}:{number}: {line.strip()}"
        for path in sorted(BACKEND.rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if LOWERING_FIELDS.search(line)
    ]
    assert not found, "A request field that lowers reasoning:\n" + "\n".join(found)

"""CI tests against the same database image that a local install runs."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PIN = re.compile(r"image:\s*\S*postgres:(\S+?)@(sha256:[0-9a-f]{64})")


def test_ci_pins_the_same_postgres_image_as_a_local_install():
    local = PIN.findall((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    ci = PIN.findall((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert local and ci
    assert set(ci) == set(local)

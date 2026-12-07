"""
Fail if overclaimed security language returns to shipped SDK paths or public docs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN = re.compile(
    r"quantum-resistant|post-quantum|quantum-safe", re.IGNORECASE
)

SCAN_PATHS = [
    REPO_ROOT / "src" / "bleujs",
    REPO_ROOT / "docs",
    REPO_ROOT / "examples",
]

SKIP_PARTS = {
    "docs/archive",
    "__pycache__",
}

ALLOWLIST = REPO_ROOT / "tests" / "security_claims_allowlist.txt"


def _is_allowlisted(rel_posix: str, line_no: int) -> bool:
    if not ALLOWLIST.is_file():
        return False
    needle = f"{rel_posix}:{line_no}"
    for raw in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line == rel_posix or line == needle:
            return True
    return False


def _iter_scanned_files():
    for root in SCAN_PATHS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            if any(part in rel for part in SKIP_PARTS):
                continue
            if path.suffix not in {".py", ".md"}:
                continue
            yield path


@pytest.mark.parametrize("path", list(_iter_scanned_files()), ids=lambda p: p.name)
def test_no_overclaimed_quantum_security_language(path: Path):
    rel = path.relative_to(REPO_ROOT).as_posix()
    violations: list[str] = []
    text = path.read_text(encoding="utf-8", errors="replace")
    for line_no, line in enumerate(text.splitlines(), start=1):
        if FORBIDDEN.search(line) and not _is_allowlisted(rel, line_no):
            violations.append(f"{rel}:{line_no}: {line.strip()}")
    assert not violations, "Overclaimed security language found:\n" + "\n".join(
        violations
    )
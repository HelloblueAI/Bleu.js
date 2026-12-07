#!/usr/bin/env python3
"""Keep one requirement line per normalized package name (last wins)."""

from __future__ import annotations

import re
import sys
from collections import OrderedDict

PKG_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)\s*")


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "ci-requirements.txt"
    lines = open(path, encoding="utf-8").read().splitlines()
    ordered: OrderedDict[str, str] = OrderedDict()
    passthrough: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            passthrough.append(line)
            continue
        match = PKG_RE.match(stripped)
        # Keep environment-/extra-specific lines distinct; only collapse duplicate
        # unmarked pins for the same package (conflicting bare pins break pip-audit).
        if ";" in stripped:
            key = f"line:{stripped.lower()}"
        elif match:
            key = match.group(1).lower()
        else:
            key = f"__anon_{len(ordered)}"
        ordered[key] = stripped
    out = passthrough + list(ordered.values())
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

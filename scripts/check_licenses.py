"""Audited SPDX license hygiene & copyleft blocklist verifier for CI."""

from __future__ import annotations

import json
import re
import subprocess
import sys

BLOCKED_PACKAGES: frozenset[str] = frozenset(
    {
        "pymupdf",
        "fitz",
        "mineru",
        "magic-pdf",
        "easyocr",
        "python-bidi",
    }
)

DENY_LICENSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bA?GPL\b", re.IGNORECASE),
    re.compile(r"\bLGPL\b", re.IGNORECASE),
    re.compile(r"\bSSPL\b", re.IGNORECASE),
    re.compile(r"\bCC-BY-NC\b", re.IGNORECASE),
    re.compile(r"\bProprietary\b", re.IGNORECASE),
)

ALLOW_LICENSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"MIT", re.IGNORECASE),
    re.compile(r"Apache", re.IGNORECASE),
    re.compile(r"BSD", re.IGNORECASE),
    re.compile(r"ISC", re.IGNORECASE),
    re.compile(r"PSF", re.IGNORECASE),
    re.compile(r"HPND", re.IGNORECASE),
    re.compile(r"MPL[- ]?2\.0|Mozilla Public License 2\.0", re.IGNORECASE),
    re.compile(r"Unlicense", re.IGNORECASE),
)


def main() -> int:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "piplicenses",
            "--format=json",
            "--ignore-packages",
            "pip",
            "setuptools",
            "wheel",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print(f"ERROR: pip-licenses failed: {proc.stderr}", file=sys.stderr)
        return 1

    packages: list[dict[str, str]] = json.loads(proc.stdout)
    violations: list[str] = []

    for pkg in packages:
        name = pkg.get("Name", "").strip()
        lic = pkg.get("License", "").strip()
        low_name = name.lower()

        if low_name in BLOCKED_PACKAGES:
            violations.append(f"BLOCKED PACKAGE: {name} ({lic})")
            continue

        if any(pat.search(lic) for pat in DENY_LICENSE_PATTERNS):
            violations.append(f"DENIED LICENSE: {name} -> {lic}")
            continue

        if not any(pat.search(lic) for pat in ALLOW_LICENSE_PATTERNS):
            violations.append(f"UNREVIEWED LICENSE: {name} -> {lic}")

    if violations:
        print("LICENSE HYGIENE CHECK FAILED:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    print(f"LICENSE HYGIENE PASSED: {len(packages)} installed packages verified clean (0 GPL/AGPL/LGPL).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

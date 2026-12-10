"""Container-only build-time license allowlist audit for Faren's sandbox image.

Executed during ``docker build`` via:
    python3 /opt/faren/license_audit.py /opt/faren/license_allowlist.json

Uses strictly Python standard library modules and never imports host ``faren`` code.
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

APPROVED_LICENSES: frozenset[str] = frozenset(
    {
        "MIT",
        "MIT-0",
        "MIT-CMU",
        "HPND",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "Apache-2.0",
        "PSF-2.0",
    }
)
_APPROVED_LOWER: frozenset[str] = frozenset(lic.lower() for lic in APPROVED_LICENSES)
_PEP503_RE = re.compile(r"[-_.]+")
_TOKEN_RE = re.compile(r"\(|\)|/|[^\s()/]+")
_COPYLEFT_OR_PROPRIETARY_RE = re.compile(
    r"(?:\b(?:a?gpl|lgpl|mpl|eupl|sspl|cpal|osl|cc-by-sa|proprietary|commercial)\b"
    r"|gnu\s+(?:general|affero|lesser)\s+public)",
    flags=re.IGNORECASE,
)

_CLASSIFIER_SPDX_MAP: dict[str, str] = {
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: MIT No Attribution License (MIT-0)": "MIT-0",
    "License :: OSI Approved :: BSD License": "BSD-3-Clause",
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: Historical Permission Notice and Disclaimer (HPND)": "HPND",
}


def normalize_package_name(name: str) -> str:
    """Normalize a Python distribution name according to PEP 503."""
    return _PEP503_RE.sub("-", name.strip()).lower()


def _tokenize_license_expression(expression: str) -> list[str]:
    return _TOKEN_RE.findall(expression.strip())


def is_approved_license(expression: str) -> bool:
    """Return True iff every license atom in a valid SPDX-like expression is approved."""
    if not isinstance(expression, str):
        return False
    tokens = _tokenize_license_expression(expression)
    if not tokens:
        return False

    pos = 0

    def parse_expr() -> bool:
        nonlocal pos
        if not parse_term():
            return False
        while pos < len(tokens):
            tok = tokens[pos]
            if tok == "/" or tok.upper() in {"OR", "AND"}:
                pos += 1
                if not parse_term():
                    return False
            else:
                break
        return True

    def parse_term() -> bool:
        nonlocal pos
        if pos >= len(tokens):
            return False
        tok = tokens[pos]
        if tok == "(":
            pos += 1
            if not parse_expr():
                return False
            if pos >= len(tokens) or tokens[pos] != ")":
                return False
            pos += 1
            return True
        if tok in {")", "/"} or tok.upper() in {"OR", "AND", "WITH"}:
            return False
        pos += 1
        return tok.lower() in _APPROVED_LOWER

    return parse_expr() and pos == len(tokens)


def validate_license_allowlist(
    installed: Mapping[str, str],
    allowlist: Mapping[str, str],
) -> list[str]:
    """Validate installed distributions against an explicit permissive license allowlist."""
    violations: list[str] = []
    normalized_allowlist: dict[str, str] = {}

    for raw_pkg, raw_license in allowlist.items():
        if not isinstance(raw_pkg, str) or not raw_pkg.strip():
            violations.append(f"Allowlist contains invalid package key: {raw_pkg!r}")
            continue
        norm_pkg = normalize_package_name(raw_pkg)
        if norm_pkg in normalized_allowlist:
            violations.append(f"Allowlist contains duplicate package entry for {norm_pkg!r}")
        if not isinstance(raw_license, str) or not is_approved_license(raw_license):
            violations.append(
                f"Allowlist entry for {raw_pkg!r} has non-approved license {raw_license!r}"
            )
        normalized_allowlist[norm_pkg] = raw_license if isinstance(raw_license, str) else ""

    for pkg in sorted(installed.keys(), key=lambda name: normalize_package_name(name)):
        reported = installed[pkg]
        norm_pkg = normalize_package_name(pkg)
        if norm_pkg not in normalized_allowlist:
            violations.append(
                f"Unlisted package {pkg!r} (reported license: {reported!r}) is not in allowlist"
            )
            continue

        if not isinstance(reported, str):
            violations.append(
                f"Package {pkg!r} has non-string license metadata of type {type(reported).__name__}"
            )
            continue

        reported_clean = reported.strip()
        if reported_clean and not is_approved_license(reported_clean):
            violations.append(
                f"Package {pkg!r} reports non-approved license metadata {reported_clean!r}"
            )

    return violations


def extract_reported_license(dist: importlib_metadata.Distribution) -> str:
    """Extract normalized SPDX-like license metadata from an installed distribution."""
    metadata = dist.metadata

    license_expr = metadata.get("License-Expression")
    if isinstance(license_expr, str) and license_expr.strip():
        return license_expr.strip()

    classifiers = metadata.get_all("Classifier") or []
    license_classifiers: list[str] = [
        c.strip() for c in classifiers if isinstance(c, str) and c.strip().startswith("License ::")
    ]
    if license_classifiers:
        mapped: list[str] = []
        for classifier in license_classifiers:
            spdx = _CLASSIFIER_SPDX_MAP.get(classifier)
            if spdx is None:
                return classifier
            if spdx not in mapped:
                mapped.append(spdx)
        if mapped:
            return " OR ".join(mapped)

    raw_license = metadata.get("License")
    if isinstance(raw_license, str):
        cleaned = raw_license.strip()
        if not cleaned or cleaned.upper() == "UNKNOWN":
            return ""
        if _COPYLEFT_OR_PROPRIETARY_RE.search(cleaned):
            return "COPYLEFT-OR-PROPRIETARY"
        if is_approved_license(cleaned):
            return cleaned
        # Free-form multi-word/multi-line legacy license text without copyleft indicators is
        # governed by the explicit human-audited allowlist entry; single-token unknown SPDX IDs
        # are returned verbatim so unapproved licenses still fail loudly.
        if "\n" not in cleaned and " " not in cleaned and "," not in cleaned:
            return cleaned

    return ""


def load_allowlist(path: Path) -> dict[str, str]:
    """Load and validate the JSON license allowlist mapping from ``path``."""
    raw_data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict) or not raw_data:
        raise ValueError(f"Allowlist {path} must contain a non-empty JSON object")

    allowlist: dict[str, str] = {}
    for key, value in raw_data.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Allowlist {path} contains invalid package key: {key!r}")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Allowlist {path} entry for {key!r} must be a non-empty string")
        norm_key = normalize_package_name(key)
        if norm_key in allowlist:
            raise ValueError(f"Allowlist {path} contains duplicate package entry for {norm_key!r}")
        allowlist[norm_key] = value.strip()
    return allowlist


def collect_installed_distributions() -> dict[str, str]:
    """Enumerate every installed Python distribution and its reported license metadata."""
    installed: dict[str, str] = {}
    for dist in importlib_metadata.distributions():
        raw_name = dist.metadata.get("Name") or dist.name
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("Encountered installed distribution with empty package Name")
        installed[raw_name.strip()] = extract_reported_license(dist)
    return installed


def main(argv: list[str] | None = None) -> int:
    """Run build-time license allowlist audit and exit non-zero on any violation."""
    args = sys.argv[1:] if argv is None else argv
    allowlist_path = Path(args[0]) if args else Path("/opt/faren/license_allowlist.json")

    try:
        allowlist = load_allowlist(allowlist_path)
        installed = collect_installed_distributions()
    except Exception as exc:
        print(f"License audit failed to initialize: {exc}", file=sys.stderr)
        return 1

    if not installed:
        print("License audit failed: no installed distributions discovered.", file=sys.stderr)
        return 1

    violations = validate_license_allowlist(installed, allowlist)
    if violations:
        print("License allowlist audit FAILED:", file=sys.stderr)
        for violation in violations:
            print(f"  - {violation}", file=sys.stderr)
        return 1

    print(f"License allowlist audit passed: {len(installed)} installed distribution(s) verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

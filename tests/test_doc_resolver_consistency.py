"""Keep the documented DoH resolver names and the supported table in step.

A resolver name here is a user-facing string: a reader copies
`resolver="doh:cloudflare"` out of a README into a call. If a document names a
resolver the table does not hold, the copy fails with a ValueError at the worst
possible moment; if a resolver is added to the table but never documented, it is
effectively unreachable. Both directions are decidable from the repository alone,
so these tests tie them together.

Evidence records under `docs/evidence/` are deliberately not scanned: they
discuss endpoints that were measured and rejected (see the Quad9 record), and a
mention there is not a promise that the option exists.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from minicpm_network_doctor.tools import _DOH_RESOLVERS, TOOLS, _validate_resolver

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC_FILES = (
    REPO_ROOT / "README.md",
    REPO_ROOT / "README_CN.md",
    REPO_ROOT / "skills" / "minicpm-network-doctor" / "SKILL.md",
    REPO_ROOT / "src" / "minicpm_network_doctor" / "system_prompt.md",
)
DOH_NAME = re.compile(r"doh:[a-z0-9][a-z0-9-]*")


def _documented_resolvers() -> dict[str, set[str]]:
    """Resolver names per user-facing document, skipping files with none."""
    found: dict[str, set[str]] = {}
    for path in DOC_FILES:
        names = set(DOH_NAME.findall(path.read_text(encoding="utf-8")))
        if names:
            found[path.relative_to(REPO_ROOT).as_posix()] = names
    return found


def test_documented_doh_resolvers_exist() -> None:
    documented = _documented_resolvers()
    assert documented, "no doh: resolver is named in any user-facing document"
    unknown = {
        path: sorted(names - set(_DOH_RESOLVERS))
        for path, names in documented.items()
        if names - set(_DOH_RESOLVERS)
    }
    assert not unknown, f"documents name resolvers the table does not provide: {unknown}"


def test_every_doh_resolver_is_documented() -> None:
    documented = set().union(*_documented_resolvers().values())
    missing = sorted(set(_DOH_RESOLVERS) - documented)
    assert not missing, f"resolvers no user-facing document mentions: {missing}"


def test_resolver_schema_lists_exactly_the_live_resolvers() -> None:
    schema = TOOLS["resolve_dns"].parameters["properties"]["resolver"]
    assert set(DOH_NAME.findall(schema["description"])) == set(_DOH_RESOLVERS)


def test_rejected_endpoint_is_not_advertised() -> None:
    """Quad9 answers HTTP 505 to this client's request shape; keep it a non-option."""
    assert "doh:quad9" not in _DOH_RESOLVERS
    with pytest.raises(ValueError, match="resolver must be one of"):
        _validate_resolver("doh:quad9")
    documented = set().union(*_documented_resolvers().values())
    assert "doh:quad9" not in documented

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from spec_harness.config import HarnessConfig, default_config
from spec_harness.persist import (
    atomic_write_text,
    max_adr_number,
    merge_adr_related_specs,
    next_adr_number,
    persist_bundle,
    safe_target,
    sanitize_slug,
)


@dataclass
class FakeAdr:
    """Structural stand-in for schemas.AdrDraft (persist.py must stay pydantic-free)."""

    title: str
    slug: str = ""
    context: str = "forces"
    decision: str = "use JWT"
    consequences: str = "stateless sessions"
    rejected_alternatives: list[str] = field(default_factory=list)
    related_specs: list[str] = field(default_factory=list)
    existing_adr_path: str | None = None


@pytest.fixture
def config(tmp_path: Path) -> HarnessConfig:
    return default_config(tmp_path)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "docs" / "specs").mkdir(parents=True)
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    return tmp_path


def test_safe_target_rejects_traversal(repo: Path, config: HarnessConfig) -> None:
    for bad in ("../evil.md", "docs/specs/../../evil.md", "docs/adr/0001-x.md", "/etc/passwd"):
        with pytest.raises(ValueError, match="must stay inside"):
            safe_target(repo, Path(config.spec_dir), bad)
    with pytest.raises(ValueError, match="non-empty"):
        safe_target(repo, Path(config.spec_dir), "")
    with pytest.raises(ValueError):
        safe_target(repo, Path(config.adr_dir), "docs/specs/a.md")


def test_safe_target_accepts_paths_inside(repo: Path, config: HarnessConfig) -> None:
    expected = (repo / "docs" / "specs" / "a.md").resolve()
    assert safe_target(repo, Path(config.spec_dir), "docs/specs/a.md") == expected
    assert safe_target(repo, Path(config.spec_dir), "./docs/specs/a.md") == expected
    assert safe_target(repo, Path(config.spec_dir), str(expected)) == expected


def test_sanitize_slug() -> None:
    assert sanitize_slug("Use JWT Tokens!") == "use-jwt-tokens"
    assert sanitize_slug("認証方式") == "decision"
    assert sanitize_slug("") == "decision"
    assert sanitize_slug("--Lock-Order--") == "lock-order"


def test_adr_numbering(repo: Path) -> None:
    adr_dir = repo / "docs" / "adr"
    assert next_adr_number(adr_dir) == 1
    (adr_dir / "0001-a.md").write_text("x", encoding="utf-8")
    (adr_dir / "0003-b.md").write_text("x", encoding="utf-8")
    (adr_dir / "notes.md").write_text("x", encoding="utf-8")
    (adr_dir / "0002-not-md.txt").write_text("x", encoding="utf-8")
    assert max_adr_number(adr_dir) == 3
    assert next_adr_number(adr_dir) == 4


def test_persist_writes_spec_and_numbers_new_adrs(repo: Path, config: HarnessConfig) -> None:
    written = persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="# 認証\n\n期限切れ時は401を返す。",
        adrs=[
            FakeAdr(title="Use JWT", slug="use-jwt"),
            FakeAdr(title="Lock order", slug="lock-order"),
        ],
    )
    assert written == [
        repo / "docs" / "specs" / "auth.md",
        repo / "docs" / "adr" / "0001-use-jwt.md",
        repo / "docs" / "adr" / "0002-lock-order.md",
    ]
    assert (repo / "docs" / "specs" / "auth.md").read_text(encoding="utf-8") == (
        "# 認証\n\n期限切れ時は401を返す。\n"
    )
    adr = (repo / "docs" / "adr" / "0001-use-jwt.md").read_text(encoding="utf-8")
    assert adr.startswith(
        '---\nadr_id: ADR-0001\ntitle: "Use JWT"\nstatus: accepted\nrelated_specs:\n'
    )
    assert "# ADR-0001: Use JWT" in adr
    assert "## Context\nforces" in adr
    assert "## Rejected Alternatives" not in adr


def test_persist_overwrites_existing_spec_cleanly(repo: Path, config: HarnessConfig) -> None:
    spec = repo / "docs" / "specs" / "auth.md"
    spec.write_text("OLD CONTENT WITH HISTORY\n", encoding="utf-8")
    (repo / "docs" / "adr" / "0005-old.md").write_text(
        "---\nrelated_specs:\n  - docs/specs/auth.md\n---\n", encoding="utf-8"
    )
    persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="NEW",
        adrs=[FakeAdr(title="New decision", slug="new-decision")],
    )
    assert spec.read_text(encoding="utf-8") == "NEW\n"
    assert (repo / "docs" / "adr" / "0006-new-decision.md").is_file()
    assert (
        (repo / "docs" / "adr" / "0005-old.md")
        .read_text(encoding="utf-8")
        .startswith("---\nrelated_specs:\n  - docs/specs/auth.md\n---\n")
    )


def test_persist_dry_run_writes_nothing(repo: Path, config: HarnessConfig) -> None:
    planned = persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="NEW",
        adrs=[FakeAdr(title="Use JWT", slug="use-jwt")],
        dry_run=True,
    )
    assert planned == [
        repo / "docs" / "specs" / "auth.md",
        repo / "docs" / "adr" / "0001-use-jwt.md",
    ]
    assert not (repo / "docs" / "specs" / "auth.md").exists()
    assert list((repo / "docs" / "adr").iterdir()) == []


def test_existing_adr_is_updated_non_destructively(repo: Path, config: HarnessConfig) -> None:
    adr_dir = repo / "docs" / "adr"
    existing = adr_dir / "0002-lock-order.md"
    original = """---
adr_id: ADR-0002
title: Lock order
status: accepted
related_specs:
  - docs/specs/payments.md
---

# ADR-0002: Lock order

## Decision
Hand-written text that must survive.

## Operations runbook
Custom section written by a human.
"""
    existing.write_text(original, encoding="utf-8")
    written = persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/billing.md",
        spec_markdown="# Billing",
        adrs=[
            FakeAdr(
                title="Lock order",
                related_specs=["docs/specs/billing.md"],
                existing_adr_path="docs/adr/0002-lock-order.md",
            ),
            FakeAdr(title="Fresh", slug="fresh"),
        ],
    )
    assert written == [
        repo / "docs" / "specs" / "billing.md",
        existing,
        adr_dir / "0003-fresh.md",
    ]
    updated = existing.read_text(encoding="utf-8")
    assert "Hand-written text that must survive." in updated
    assert "## Operations runbook\nCustom section written by a human." in updated
    assert "related_specs:\n  - docs/specs/payments.md\n  - docs/specs/billing.md\n---" in updated
    assert "## Context\nforces" not in updated  # the template body was not rendered over it

    # Running again with the same path adds nothing (no duplicates).
    persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/billing.md",
        spec_markdown="# Billing v2",
        adrs=[
            FakeAdr(
                title="Lock order",
                related_specs=["docs/specs/billing.md"],
                existing_adr_path="docs/adr/0002-lock-order.md",
            )
        ],
    )
    assert existing.read_text(encoding="utf-8") == updated
    assert sorted(path.name for path in adr_dir.iterdir()) == [
        "0002-lock-order.md",
        "0003-fresh.md",
    ]


def test_existing_adr_path_outside_adr_dir_is_rejected(repo: Path, config: HarnessConfig) -> None:
    spec = repo / "docs" / "specs" / "auth.md"
    spec.write_text("x", encoding="utf-8")
    for bad in ("../0002-x.md", "docs/specs/auth.md", "/etc/passwd"):
        with pytest.raises(ValueError, match="must stay inside"):
            persist_bundle(
                repo,
                config,
                target_spec_path="docs/specs/auth.md",
                spec_markdown="y",
                adrs=[
                    FakeAdr(
                        title="t",
                        slug="s",
                        related_specs=["docs/specs/auth.md"],
                        existing_adr_path=bad,
                    )
                ],
            )
    assert spec.read_text(encoding="utf-8") == "x"


def test_existing_adr_path_that_does_not_exist_creates_a_new_adr(
    repo: Path, config: HarnessConfig
) -> None:
    written = persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="x",
        adrs=[
            FakeAdr(
                title="Gone",
                slug="gone",
                related_specs=["docs/specs/auth.md"],
                existing_adr_path="docs/adr/0009-gone.md",
            )
        ],
    )
    assert written[1] == repo / "docs" / "adr" / "0001-gone.md"
    assert "adr_id: ADR-0001" in written[1].read_text(encoding="utf-8")


# --- merge_adr_related_specs: the three frontmatter patterns ---------------------


def test_merge_appends_missing_paths_to_existing_list_without_duplicates() -> None:
    original = """---
adr_id: ADR-0002
status: accepted
related_specs:
  - docs/specs/a.md
  - "docs/specs/b.md"
---
Body line 1
Body line 2
"""
    merged = merge_adr_related_specs(
        original, ["docs/specs/b.md", "docs/specs/c.md", "docs/specs/a.md"]
    )
    assert merged == original.replace(
        '  - "docs/specs/b.md"\n', '  - "docs/specs/b.md"\n  - docs/specs/c.md\n'
    )
    assert merge_adr_related_specs(original, ["docs/specs/a.md"]) == original


def test_merge_keeps_the_indentation_style_of_the_existing_list() -> None:
    original = "---\nrelated_specs:\n    - docs/specs/a.md\nstatus: accepted\n---\nBody\n"
    merged = merge_adr_related_specs(original, ["docs/specs/b.md"])
    assert "    - docs/specs/b.md\nstatus: accepted" in merged


def test_merge_handles_flow_style_and_empty_lists() -> None:
    flow = "---\nrelated_specs: [docs/specs/a.md, 'docs/specs/b.md']\n---\nBody\n"
    assert (
        merge_adr_related_specs(flow, ["docs/specs/c.md"])
        == "---\nrelated_specs: [docs/specs/a.md, 'docs/specs/b.md', docs/specs/c.md]\n---\nBody\n"
    )
    assert merge_adr_related_specs(flow, ["docs/specs/a.md"]) == flow
    empty_flow = "---\nrelated_specs: []\n---\nBody\n"
    assert (
        merge_adr_related_specs(empty_flow, ["docs/specs/c.md"])
        == "---\nrelated_specs: [docs/specs/c.md]\n---\nBody\n"
    )
    null = "---\nrelated_specs:\n---\nBody\n"
    assert (
        merge_adr_related_specs(null, ["docs/specs/c.md"])
        == "---\nrelated_specs:\n  - docs/specs/c.md\n---\nBody\n"
    )


def test_merge_inserts_related_specs_into_frontmatter_without_the_key() -> None:
    original = (
        "---\nadr_id: ADR-0003\ntitle: Something\nstatus: accepted\n---\n\n## Decision\nBody.\n"
    )
    merged = merge_adr_related_specs(original, ["docs/specs/x.md"])
    assert merged == (
        "---\nadr_id: ADR-0003\ntitle: Something\nstatus: accepted\n"
        "related_specs:\n  - docs/specs/x.md\n---\n\n## Decision\nBody.\n"
    )


def test_merge_prepends_minimal_frontmatter_when_there_is_none() -> None:
    original = "# ADR-0004: Hand written\n\nEverything here was written by a human.\n"
    merged = merge_adr_related_specs(original, ["docs/specs/x.md", "docs/specs/y.md"])
    assert merged == (
        "---\nstatus: accepted\nrelated_specs:\n  - docs/specs/x.md\n  - docs/specs/y.md\n---\n\n"
        + original
    )
    assert (
        merge_adr_related_specs("", ["docs/specs/x.md"])
        == "---\nstatus: accepted\nrelated_specs:\n  - docs/specs/x.md\n---\n"
    )


def test_merge_does_not_treat_a_later_hr_as_frontmatter() -> None:
    original = "Intro\n\n---\n\nMore\n"
    merged = merge_adr_related_specs(original, ["docs/specs/x.md"])
    assert merged.startswith(
        "---\nstatus: accepted\nrelated_specs:\n  - docs/specs/x.md\n---\n\nIntro\n"
    )
    assert merge_adr_related_specs(original, ["docs/specs/x.md"]).endswith(original)


def test_atomic_write_text_replaces_content_and_leaves_no_temp_files(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "file.md"
    atomic_write_text(target, "one")
    atomic_write_text(target, "two")
    assert target.read_text(encoding="utf-8") == "two"
    assert [path.name for path in target.parent.iterdir()] == ["file.md"]

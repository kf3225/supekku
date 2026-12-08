import os
import stat
from pathlib import Path

import pytest

from spec_harness.config import HarnessConfig, default_config
from spec_harness.persist import (
    ExistingAdrLink,
    NewAdr,
    atomic_write_text,
    max_adr_number,
    merge_adr_related_specs,
    next_adr_number,
    persist_bundle,
    resolve_dir,
    safe_target,
    sanitize_slug,
)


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
        with pytest.raises(ValueError):
            safe_target(repo, Path(config.spec_dir), bad)
    with pytest.raises(ValueError, match="must stay inside"):
        safe_target(repo, Path(config.spec_dir), "docs/adr/0001-x.md")
    with pytest.raises(ValueError, match="non-empty"):
        safe_target(repo, Path(config.spec_dir), "")
    with pytest.raises(ValueError):
        safe_target(repo, Path(config.adr_dir), "docs/specs/a.md")


def test_safe_target_rejects_directories(repo: Path, config: HarnessConfig) -> None:
    """A directory would only fail at write time after every LLM call; reject it up front."""
    with pytest.raises(ValueError, match="not a directory"):
        safe_target(repo, Path(config.spec_dir), "docs/specs")
    (repo / "docs" / "specs" / "folder").mkdir()
    with pytest.raises(ValueError, match="not a directory"):
        safe_target(repo, Path(config.spec_dir), "docs/specs/folder")
    with pytest.raises(ValueError, match="not a directory"):
        safe_target(repo, Path(config.spec_dir), "docs/specs/folder/")


def test_safe_target_accepts_paths_inside(repo: Path, config: HarnessConfig) -> None:
    expected = (repo / "docs" / "specs" / "a.md").resolve()
    assert safe_target(repo, Path(config.spec_dir), "docs/specs/a.md") == expected
    assert safe_target(repo, Path(config.spec_dir), "./docs/specs/a.md") == expected
    assert safe_target(repo, Path(config.spec_dir), str(expected)) == expected


def test_resolve_dir_validates_configured_directories(repo: Path) -> None:
    assert resolve_dir(repo, "docs/adr") == (repo / "docs" / "adr").resolve()
    for bad in ("/etc", "../x", "", "docs/../adr"):
        with pytest.raises(ValueError):
            resolve_dir(repo, bad)


def test_persist_rejects_adr_directory_outside_repository(
    repo: Path, config: HarnessConfig
) -> None:
    other = repo / "docs" / "adr"
    other.rmdir()
    outside = repo.parent / f"{repo.name}-external-adrs"
    outside.mkdir()
    other.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="must stay inside"):
        persist_bundle(
            repo,
            config,
            target_spec_path="docs/specs/new.md",
            spec_markdown="# Design",
            adrs=[NewAdr(title="Decision", slug="decision", decision="Use the current API.")],
        )
    assert not (repo / "docs/specs/new.md").exists()
    assert list(outside.iterdir()) == []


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
            NewAdr(title="Use JWT", slug="use-jwt", decision="Use JWT for sessions."),
            NewAdr(title="Lock order", slug="lock-order", decision="Lock A then B."),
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
        '---\nadr_id: ADR-0001\ntitle: "Use JWT"\nstatus: accepted\nrelated_specs:\n  []\n---\n'
    )
    assert "# ADR-0001: Use JWT" in adr
    assert "## Decision\nUse JWT for sessions.\n" in adr
    assert "## Context" not in adr  # empty sections are omitted
    assert "## Rejected Alternatives" not in adr
    linked = persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="x",
        adrs=[
            NewAdr(
                title='T: "quoted"',
                slug="t",
                decision="Choose T.",
                related_specs=("docs/specs/a.md",),
                rejected_alternatives=("Sessions",),
            )
        ],
    )
    assert written[1].name == "0001-use-jwt.md" and linked[1].name == "0003-t.md"
    text = linked[1].read_text(encoding="utf-8")
    assert 'title: "T: \\"quoted\\""\n' in text
    assert 'related_specs:\n  - "docs/specs/a.md"\n' in text  # JSON quoting keeps YAML intact
    assert "## Rejected Alternatives\n- Sessions\n" in text


def test_persist_overwrites_existing_spec_cleanly(repo: Path, config: HarnessConfig) -> None:
    spec = repo / "docs" / "specs" / "auth.md"
    spec.write_text("OLD CONTENT WITH HISTORY\n", encoding="utf-8")
    old_adr = repo / "docs" / "adr" / "0005-old.md"
    old_adr.write_text("---\nrelated_specs:\n  - docs/specs/auth.md\n---\n", encoding="utf-8")
    persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="NEW",
        adrs=[NewAdr(title="New decision", slug="new-decision", decision="Use the new API.")],
    )
    assert spec.read_text(encoding="utf-8") == "NEW\n"
    assert (repo / "docs" / "adr" / "0006-new-decision.md").is_file()
    assert old_adr.read_text(encoding="utf-8").startswith(
        "---\nrelated_specs:\n  - docs/specs/auth.md\n---\n"
    )


def test_persist_dry_run_writes_nothing(repo: Path, config: HarnessConfig) -> None:
    planned = persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/auth.md",
        spec_markdown="NEW",
        adrs=[NewAdr(title="Use JWT", slug="use-jwt", decision="Use JWT for sessions.")],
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
            ExistingAdrLink(
                path="docs/adr/0002-lock-order.md", related_specs=("docs/specs/billing.md",)
            ),
            NewAdr(title="Fresh", slug="fresh", decision="d"),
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
    assert 'related_specs:\n  - docs/specs/payments.md\n  - "docs/specs/billing.md"\n---' in updated
    assert "## Context" not in updated  # the template body was not rendered over it

    # Running again with the same path adds nothing (no duplicates).
    persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/billing.md",
        spec_markdown="# Billing v2",
        adrs=[
            ExistingAdrLink(
                path="docs/adr/0002-lock-order.md", related_specs=("docs/specs/billing.md",)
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
        with pytest.raises(ValueError):
            persist_bundle(
                repo,
                config,
                target_spec_path="docs/specs/auth.md",
                spec_markdown="y",
                adrs=[ExistingAdrLink(path=bad, related_specs=("docs/specs/auth.md",))],
            )
    assert spec.read_text(encoding="utf-8") == "x"


def test_existing_adr_path_that_does_not_exist_is_an_error(
    repo: Path, config: HarnessConfig
) -> None:
    """A hallucinated link must never silently create a numbered ADR file."""
    with pytest.raises(ValueError, match="does not exist"):
        persist_bundle(
            repo,
            config,
            target_spec_path="docs/specs/auth.md",
            spec_markdown="x",
            adrs=[
                ExistingAdrLink(path="docs/adr/0009-gone.md", related_specs=("docs/specs/auth.md",))
            ],
        )
    assert not (repo / "docs" / "specs" / "auth.md").exists()
    assert list((repo / "docs" / "adr").iterdir()) == []


def test_existing_adr_keeps_crlf_and_appends_missing_links_once(
    repo: Path, config: HarnessConfig
) -> None:
    path = "docs/adr/0001-lock.md"
    body = b"\r\n## Runbook\r\nKeep every byte."
    frontmatter = (
        b'---\r\nrelated_specs: # links\r\n  - "docs/specs/a.md" # still linked\r\n...\r\n'
    )
    (repo / path).write_bytes(frontmatter + body)
    persist_bundle(
        repo,
        config,
        target_spec_path="docs/specs/b.md",
        spec_markdown="# B",
        adrs=[ExistingAdrLink(path, ("docs/specs/a.md", "docs/specs/b.md", "docs/specs/b.md"))],
    )
    assert (repo / path).read_bytes() == (
        frontmatter.removesuffix(b"...\r\n") + b'  - "docs/specs/b.md"\r\n...\r\n' + body
    )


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
        '  - "docs/specs/b.md"\n', '  - "docs/specs/b.md"\n  - "docs/specs/c.md"\n'
    )
    assert merge_adr_related_specs(original, ["docs/specs/a.md"]) == original


def test_merge_keeps_the_indentation_style_of_the_existing_list() -> None:
    original = "---\nrelated_specs:\n    - docs/specs/a.md\nstatus: accepted\n---\nBody\n"
    merged = merge_adr_related_specs(original, ["docs/specs/b.md"])
    assert '    - "docs/specs/b.md"\nstatus: accepted' in merged


def test_merge_handles_flow_style_and_empty_lists() -> None:
    flow = "---\nrelated_specs: [docs/specs/a.md, 'docs/specs/b.md']\n---\nBody\n"
    assert (
        merge_adr_related_specs(flow, ["docs/specs/c.md"])
        == "---\nrelated_specs: [docs/specs/a.md, 'docs/specs/b.md', \"docs/specs/c.md\"]\n"
        "---\nBody\n"
    )
    assert merge_adr_related_specs(flow, ["docs/specs/a.md"]) == flow
    empty_flow = "---\nrelated_specs: []\n---\nBody\n"
    assert (
        merge_adr_related_specs(empty_flow, ["docs/specs/c.md"])
        == '---\nrelated_specs: ["docs/specs/c.md"]\n---\nBody\n'
    )
    null = "---\nrelated_specs:\n---\nBody\n"
    assert (
        merge_adr_related_specs(null, ["docs/specs/c.md"])
        == '---\nrelated_specs:\n  - "docs/specs/c.md"\n---\nBody\n'
    )


def test_merge_preserves_flow_list_quoting_and_comments() -> None:
    original = '---\nrelated_specs: ["docs/specs/a,b.md"] # keep\n---\nBody\n'
    paths = ["docs/specs/a,b.md", "docs/specs/c,d.md"]
    merged = merge_adr_related_specs(original, paths)
    assert merged == (
        '---\nrelated_specs: ["docs/specs/a,b.md", "docs/specs/c,d.md"] # keep\n---\nBody\n'
    )
    assert merge_adr_related_specs(merged, paths) == merged


def test_merge_quotes_paths_so_newlines_cannot_break_the_frontmatter() -> None:
    original = "---\nrelated_specs:\n  - docs/specs/a.md\n---\nBody\n"
    merged = merge_adr_related_specs(original, ["docs/specs/x.md\ninjected: true\n---"])
    assert merged.count("\n---") == 1  # the frontmatter still ends exactly once
    assert '  - "docs/specs/x.md\\ninjected: true\\n---"\n' in merged


def test_merge_inserts_related_specs_into_frontmatter_without_the_key() -> None:
    original = (
        "---\nadr_id: ADR-0003\ntitle: Something\nstatus: accepted\n---\n\n## Decision\nBody.\n"
    )
    merged = merge_adr_related_specs(original, ["docs/specs/x.md"])
    assert merged == (
        "---\nadr_id: ADR-0003\ntitle: Something\nstatus: accepted\n"
        'related_specs:\n  - "docs/specs/x.md"\n---\n\n## Decision\nBody.\n'
    )


def test_merge_prepends_minimal_frontmatter_when_there_is_none() -> None:
    original = "# ADR-0004: Hand written\n\nEverything here was written by a human.\n"
    merged = merge_adr_related_specs(original, ["docs/specs/x.md", "docs/specs/y.md"])
    assert merged == (
        "---\nstatus: accepted\nrelated_specs:\n"
        '  - "docs/specs/x.md"\n  - "docs/specs/y.md"\n---\n\n' + original
    )
    assert (
        merge_adr_related_specs("", ["docs/specs/x.md"])
        == '---\nstatus: accepted\nrelated_specs:\n  - "docs/specs/x.md"\n---\n'
    )


def test_merge_does_not_treat_a_later_hr_as_frontmatter() -> None:
    original = "Intro\n\n---\n\nMore\n"
    merged = merge_adr_related_specs(original, ["docs/specs/x.md"])
    assert merged.startswith(
        '---\nstatus: accepted\nrelated_specs:\n  - "docs/specs/x.md"\n---\n\nIntro\n'
    )
    assert merged.endswith(original)


def test_atomic_write_text_replaces_content_and_leaves_no_temp_files(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "file.md"
    atomic_write_text(target, "one")
    atomic_write_text(target, "two")
    assert target.read_text(encoding="utf-8") == "two"
    assert [path.name for path in target.parent.iterdir()] == ["file.md"]


def test_atomic_write_text_preserves_file_mode(tmp_path: Path) -> None:
    """``mkstemp`` creates 0600 files; replacing a 0644 file must not shrink its mode."""
    target = tmp_path / "mode.md"
    target.write_text("first", encoding="utf-8")
    os.chmod(target, 0o644)
    atomic_write_text(target, "second")
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    os.chmod(target, 0o600)
    atomic_write_text(target, "third")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

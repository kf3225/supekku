import json
from pathlib import Path

import pytest

from spec_harness import cli
from spec_harness.config import CONFIG_FILENAME, load_config
from spec_harness.hosts.claude import (
    HOOK_COMMAND,
    HOOK_MATCHER,
    ClaudeHost,
    merge_settings,
    read_skill_template,
)
from spec_harness.init_cmd import run_init
from spec_harness.persist import atomic_write_text

SETTINGS = Path(".claude/settings.json")
SKILL = Path(".claude/skills/stateless-spec-writer/SKILL.md")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    return fake_home


def our_hooks(settings: dict[str, object]) -> list[dict[str, object]]:
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return []
    pre_tool_use = hooks.get("PreToolUse")
    if not isinstance(pre_tool_use, list):
        return []
    return [
        entry
        for entry in pre_tool_use
        if isinstance(entry, dict) and entry.get("matcher") == HOOK_MATCHER
    ]


def test_init_creates_config_skill_and_hook_settings(tmp_path: Path, home: Path) -> None:
    created = run_init(
        host="claude",
        global_install=False,
        repo_root=tmp_path,
        spec_dir="docs/specs",
        adr_dir="docs/adr",
        language="ja",
    )
    assert created == [tmp_path / CONFIG_FILENAME, tmp_path / SKILL, tmp_path / SETTINGS]
    config = load_config(tmp_path)
    assert config.language == "ja"
    assert config.spec_dir == "docs/specs"
    assert config.adr_dir == "docs/adr"
    skill = (tmp_path / SKILL).read_text(encoding="utf-8")
    assert skill.startswith("---\nname: stateless-spec-writer\n")
    assert "spec-harness run" in skill
    assert "edit_log" in skill
    settings = json.loads((tmp_path / SETTINGS).read_text(encoding="utf-8"))
    (entry,) = our_hooks(settings)
    assert entry["hooks"] == [{"type": "command", "command": HOOK_COMMAND}]
    assert not (home / ".claude").exists()


def test_init_preserves_existing_settings_and_merges_once(tmp_path: Path, home: Path) -> None:
    settings_path = tmp_path / SETTINGS
    settings_path.parent.mkdir(parents=True)
    existing = {
        "model": "sonnet",
        "permissions": {"allow": ["Bash(git:*)"]},
        "hooks": {
            "PostToolUse": [
                {"matcher": "Write", "hooks": [{"type": "command", "command": "echo hi"}]}
            ],
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo other"}]}
            ],
        },
    }
    atomic_write_text(settings_path, json.dumps(existing, indent=4) + "\n")
    run_init(host="claude", global_install=False, repo_root=tmp_path)
    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert merged["model"] == "sonnet"
    assert merged["permissions"] == {"allow": ["Bash(git:*)"]}
    assert merged["hooks"]["PostToolUse"] == existing["hooks"]["PostToolUse"]
    pre = merged["hooks"]["PreToolUse"]
    assert pre[0] == existing["hooks"]["PreToolUse"][0]
    assert len(pre) == 2
    assert len(our_hooks(merged)) == 1

    before = settings_path.read_text(encoding="utf-8")
    run_init(host="claude", global_install=False, repo_root=tmp_path)
    assert settings_path.read_text(encoding="utf-8") == before  # idempotent, untouched
    assert len(our_hooks(json.loads(before))) == 1


def test_init_does_not_overwrite_existing_config(tmp_path: Path, home: Path) -> None:
    (tmp_path / CONFIG_FILENAME).write_text('{"language": "en"}', encoding="utf-8")
    created = run_init(host="claude", global_install=False, repo_root=tmp_path, language="ja")
    assert tmp_path / CONFIG_FILENAME not in created
    assert load_config(tmp_path).language == "en"


def test_init_global_installs_into_home_without_project_config(tmp_path: Path, home: Path) -> None:
    created = run_init(host="claude", global_install=True, repo_root=tmp_path)
    assert created == [home / SKILL, home / SETTINGS]
    assert (home / SKILL).is_file()
    assert (home / SETTINGS).is_file()
    assert not (tmp_path / CONFIG_FILENAME).exists()
    assert not (tmp_path / ".claude").exists()


def test_init_validates_before_writing(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(ValueError, match="Unknown host"):
        run_init(host="cursor", global_install=False, repo_root=repo)
    with pytest.raises(ValueError, match="--lang"):
        run_init(host="claude", global_install=False, repo_root=repo, language="fr")
    with pytest.raises(ValueError, match="--spec-dir"):
        run_init(host="claude", global_install=False, repo_root=repo, spec_dir="../x")
    assert list(repo.iterdir()) == []


def test_invalid_settings_json_is_not_destroyed(tmp_path: Path, home: Path) -> None:
    settings_path = tmp_path / SETTINGS
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        run_init(host="claude", global_install=False, repo_root=tmp_path)
    assert settings_path.read_text(encoding="utf-8") == "{not json"


def test_merge_settings_handles_missing_sections() -> None:
    settings, already = merge_settings({})
    assert not already
    assert len(our_hooks(settings)) == 1
    _, already = merge_settings(settings)
    assert already
    with pytest.raises(ValueError):
        merge_settings({"hooks": {"PreToolUse": {"not": "a list"}}})


def test_cli_init_reports_created_paths(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        cli.main(["init", "--repo-root", str(tmp_path), "--lang", "en", "--adr-dir", "decisions"])
        == 0
    )
    out = capsys.readouterr().out
    assert str(tmp_path / CONFIG_FILENAME) in out
    assert str(tmp_path / SKILL) in out
    config = load_config(tmp_path)
    assert config.language == "en"
    assert config.adr_dir == "decisions"
    assert ClaudeHost().name == "claude"


def test_skill_is_discoverable_by_npx_skills() -> None:
    """Exactly one SKILL.md lives in the repo, named after its directory (Agent Skills spec)."""
    repo_root = Path(__file__).resolve().parents[1]
    skip = {".venv", ".git", ".ruff_cache", ".pytest_cache", "__pycache__"}
    skills = [
        path
        for path in repo_root.rglob("SKILL.md")
        if not any(part in skip for part in path.relative_to(repo_root).parts)
    ]
    (skill,) = skills
    assert skill.parent.name == "stateless-spec-writer"
    assert skill.parent.parent.name == "assets"
    text = skill.read_text(encoding="utf-8")
    frontmatter = text.split("---", 2)[1]
    assert "name: stateless-spec-writer\n" in frontmatter
    description = next(line for line in frontmatter.splitlines() if line.startswith("description:"))
    assert len(description) <= 1024 and "design spec" in description
    assert read_skill_template() == text
    assert "npx skills" not in text  # the skill itself must not depend on the installer

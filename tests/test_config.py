import json
import re
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from spec_harness.config import (
    CONFIG_FILENAME,
    DEFAULT_ADR_DIR,
    DEFAULT_SPEC_DIR,
    ENV_HOST,
    ENV_LANGUAGE,
    ENV_MODEL_PREFIX,
    ENV_RUNNER,
    VocabOverride,
    default_config,
    find_config_path,
    global_config_path,
    load_config,
    render_config_template,
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point HOME at an empty directory so the developer's global config never leaks in."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    return fake_home


def write_config(repo_root: Path, body: str) -> Path:
    path = repo_root / CONFIG_FILENAME
    path.write_text(body, encoding="utf-8")
    return path


def test_defaults_when_no_file_exists(tmp_path: Path, home: Path) -> None:
    config = load_config(tmp_path)
    assert config.repo_root == tmp_path.resolve()
    assert config.spec_dir == DEFAULT_SPEC_DIR
    assert config.adr_dir == DEFAULT_ADR_DIR
    assert config.language == "auto"
    assert config.host == "claude"
    assert config.runner_provider == "claude-cli"
    assert config.timeout_sec == 300.0
    assert config.layer1_lint_retries == 2
    assert config.layer2_review_retries == 2
    assert config.config_path is None
    assert find_config_path(tmp_path) is None


def test_project_config_is_loaded(tmp_path: Path, home: Path) -> None:
    write_config(
        tmp_path,
        """{
        // comment
        "language": "ja",
        "paths": { "spec_dir": "specs/", "adr_dir": "adr" },
        "host": "cursor",
        "runner": {
          "provider": "claude-cli",
          "models": { "scout": "opus" },
          "timeout_sec": 42,
          "options": { "note": "plain options are allowed anywhere" },
        },
        "retries": { "layer1_lint": 0, "layer2_review": 5 },
      }
      """,
    )
    config = load_config(tmp_path)
    assert config.config_path == tmp_path / CONFIG_FILENAME
    assert config.language == "ja"
    assert config.spec_dir == "specs"
    assert config.adr_dir == "adr"
    assert config.host == "cursor"
    assert isinstance(config.models, frozendict)
    assert config.models["scout"] == "opus"
    assert config.models["writer"] == "sonnet"  # defaults fill missing roles
    assert config.timeout_sec == 42.0
    assert config.layer1_lint_retries == 0
    assert config.layer2_review_retries == 5
    assert isinstance(config.runner_options, frozendict)
    assert config.runner_options["note"] == "plain options are allowed anywhere"
    assert config.model("reviewer") == "sonnet"
    with pytest.raises(ValueError, match="Unknown model role"):
        config.model("auditor")


def test_explicit_config_path_wins_over_project_file(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"language": "ja"}')
    explicit = tmp_path / "custom.jsonc"
    explicit.write_text('{"language": "en"}', encoding="utf-8")
    assert find_config_path(tmp_path, explicit) == explicit
    config = load_config(tmp_path, config_path=explicit)
    assert config.config_path == explicit
    assert config.language == "en"


def test_explicit_config_path_must_exist(tmp_path: Path, home: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path, config_path=tmp_path / "missing.jsonc")


def test_global_config_is_used_when_project_has_none(tmp_path: Path, home: Path) -> None:
    global_path = home / ".config" / "spec-harness" / "config.jsonc"
    global_path.parent.mkdir(parents=True)
    global_path.write_text('{"language": "en", "paths": {"spec_dir": "docs/design"}}', "utf-8")
    assert global_config_path() == global_path
    config = load_config(tmp_path)
    assert config.config_path == global_path
    assert config.language == "en"
    assert config.spec_dir == "docs/design"
    write_config(tmp_path, '{"language": "ja"}')
    assert load_config(tmp_path).language == "ja"  # project file has precedence


def test_environment_overrides(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"language": "ja", "host": "cursor"}')
    environ = {
        ENV_LANGUAGE: "en",
        ENV_HOST: "other-host",
        ENV_RUNNER: "claude-cli",
        ENV_MODEL_PREFIX + "SCOUT": "opus",
        ENV_MODEL_PREFIX + "WRITER": "haiku",
    }
    config = load_config(tmp_path, environ=environ)
    assert config.language == "en"
    assert config.host == "other-host"
    assert config.models["scout"] == "opus"
    assert config.models["writer"] == "haiku"
    assert config.models["reviewer"] == "sonnet"


def test_environment_language_via_monkeypatch(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_LANGUAGE, "ja")
    assert load_config(tmp_path).language == "ja"
    monkeypatch.setenv(ENV_LANGUAGE, "klingon")
    with pytest.raises(ValueError, match="SPEC_HARNESS_LANGUAGE"):
        load_config(tmp_path)


def test_vocab_overrides_are_loaded(tmp_path: Path, home: Path) -> None:
    write_config(
        tmp_path,
        """{
        "lint": {
          "vocab": {
            "ja": {
              "add": { "future_temporary_phrases": ["なにか"] },
              "remove": { "past_meta_verb_stems": ["採用"] },
            },
            "en": { "add": { "forbidden_headings": ["Roadmap 2024"] }, "remove": {} },
          },
        },
      }
      """,
    )
    config = load_config(tmp_path)
    assert isinstance(config.lint_vocab_overrides, frozendict)
    ja = config.lint_vocab_overrides["ja"]
    assert isinstance(ja, VocabOverride)
    assert isinstance(ja.add, frozendict)
    assert ja.add["future_temporary_phrases"] == ("なにか",)
    assert ja.remove["past_meta_verb_stems"] == ("採用",)
    assert config.lint_vocab_overrides["en"].add["forbidden_headings"] == ("Roadmap 2024",)
    assert config.lint_vocab_overrides["en"].remove == frozendict()


def test_unknown_vocab_category_raises(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"lint": {"vocab": {"ja": {"add": {"bogus": ["x"]}}}}}')
    with pytest.raises(ValueError, match="unknown vocab category 'bogus'"):
        load_config(tmp_path)
    write_config(tmp_path, '{"lint": {"vocab": {"en": {"remove": {"nope": []}}}}}')
    with pytest.raises(ValueError, match="unknown vocab category 'nope'"):
        load_config(tmp_path)


def test_unknown_vocab_language_raises(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"lint": {"vocab": {"fr": {"add": {}}}}}')
    with pytest.raises(ValueError, match="unknown language 'fr'"):
        load_config(tmp_path)


def test_vocab_entries_must_be_string_lists(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"lint": {"vocab": {"ja": {"add": {"forbidden_headings": [1]}}}}}')
    with pytest.raises(ValueError, match="list of strings"):
        load_config(tmp_path)


def test_invalid_language_raises(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"language": "auto-ish"}')
    with pytest.raises(ValueError, match="language"):
        load_config(tmp_path)


@pytest.mark.parametrize("paths", [{"spec_dir": "/etc"}, {"adr_dir": "../x"}, {"spec_dir": ""}])
def test_invalid_paths_raise(tmp_path: Path, home: Path, paths: dict[str, str]) -> None:
    write_config(tmp_path, json.dumps({"paths": paths}))
    with pytest.raises(ValueError, match="paths\\."):
        load_config(tmp_path)


def test_invalid_numeric_settings_raise(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"runner": {"timeout_sec": 0}, "retries": {"layer1_lint": -1}}')
    with pytest.raises(ValueError, match="timeout_sec"):
        load_config(tmp_path)
    write_config(tmp_path, '{"retries": {"layer2_review": "many"}}')
    with pytest.raises(ValueError, match="layer2_review"):
        load_config(tmp_path)


def test_unknown_model_role_raises(tmp_path: Path, home: Path) -> None:
    write_config(tmp_path, '{"runner": {"models": {"auditor": "opus"}}}')
    with pytest.raises(ValueError, match="unknown role 'auditor'"):
        load_config(tmp_path)


def test_template_round_trips(tmp_path: Path, home: Path) -> None:
    path = tmp_path / CONFIG_FILENAME
    path.write_text(
        render_config_template(spec_dir="design/specs", adr_dir="design/adr", language="ja"),
        encoding="utf-8",
    )
    config = load_config(tmp_path)
    assert config.spec_dir == "design/specs"
    assert config.adr_dir == "design/adr"
    assert config.language == "ja"
    assert config.lint_vocab_overrides == frozendict()


def test_config_is_immutable(tmp_path: Path) -> None:
    config = default_config(tmp_path)
    assert isinstance(config.models, frozendict)
    with pytest.raises(TypeError):
        cast(dict[str, str], config.models)["scout"] = "x"
    with pytest.raises(AttributeError):  # dataclasses.FrozenInstanceError
        config.__setattr__("language", "en")
    updated = replace(config, language="en")
    assert updated.language == "en"
    assert config.language == "auto"


def test_machine_options_are_rejected_from_repository_config(tmp_path: Path, home: Path) -> None:
    """A checked-out repository must not choose which binary runs or add CLI arguments."""
    for option in ("cli_path", "extra_args"):
        write_config(tmp_path, json.dumps({"runner": {"options": {option: "/bin/sh"}}}))
        with pytest.raises(ValueError, match=re.escape(f"runner.options.{option}")):
            load_config(tmp_path)


def test_machine_options_are_allowed_from_user_config_and_explicit_path(
    tmp_path: Path, home: Path
) -> None:
    body = '{"runner": {"options": {"cli_path": "/opt/claude", "extra_args": ["--debug"]}}}'
    write_config(tmp_path, body)
    with pytest.raises(ValueError, match="cli_path"):
        load_config(tmp_path)  # repository-local: rejected
    explicit = tmp_path / "mine.jsonc"
    explicit.write_text(body, encoding="utf-8")
    trusted = load_config(tmp_path, config_path=explicit)
    assert trusted.runner_options["cli_path"] == "/opt/claude"
    global_path = home / ".config" / "spec-harness" / "config.jsonc"
    global_path.parent.mkdir(parents=True)
    global_path.write_text(body, encoding="utf-8")
    (tmp_path / CONFIG_FILENAME).unlink()
    from_user = load_config(tmp_path)
    assert from_user.config_path == global_path
    assert from_user.runner_options["cli_path"] == "/opt/claude"
    assert from_user.runner_options["extra_args"] == ["--debug"]


@pytest.mark.parametrize("model", ["-p", "--model", "", "sonnet --danger"])
def test_model_aliases_cannot_smuggle_cli_flags(tmp_path: Path, home: Path, model: str) -> None:
    write_config(tmp_path, json.dumps({"runner": {"models": {"scout": model}}}))
    with pytest.raises(ValueError, match=re.escape("runner.models.scout")):
        load_config(tmp_path)
    (tmp_path / CONFIG_FILENAME).unlink()
    with pytest.raises(ValueError, match="SPEC_HARNESS_MODEL_SCOUT"):
        load_config(tmp_path, environ={"SPEC_HARNESS_MODEL_SCOUT": model or " "})
    write_config(
        tmp_path, '{"runner": {"models": {"writer": "us.anthropic.claude-sonnet-4-5:v1:x"}}}'
    )
    assert load_config(tmp_path).models["writer"] == "us.anthropic.claude-sonnet-4-5:v1:x"
    # Surrounding whitespace is trimmed; inner characters are not.
    assert (
        load_config(tmp_path, environ={"SPEC_HARNESS_MODEL_SCOUT": " haiku\n"}).models["scout"]
        == "haiku"
    )


def test_paths_reject_control_characters_and_template_quotes_values(
    tmp_path: Path, home: Path
) -> None:
    write_config(tmp_path, '{"paths": {"spec_dir": "docs/\\nspecs"}}')
    with pytest.raises(ValueError, match="control characters"):
        load_config(tmp_path)
    template = render_config_template(spec_dir='docs/"quoted"', adr_dir="docs/決定", language="en")
    assert '"spec_dir": "docs/\\"quoted\\""'.replace("\\_", "_") in template
    template_path = tmp_path / "template.jsonc"
    template_path.write_text(template, encoding="utf-8")
    config = load_config(tmp_path, config_path=template_path)
    assert config.spec_dir == 'docs/"quoted"'
    assert config.adr_dir == "docs/決定"
    assert config.language == "en"

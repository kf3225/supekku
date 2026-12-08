"""Load ``.spec-harness.jsonc`` into an immutable :class:`HarnessConfig` (stdlib only).

Search order: explicit ``--config`` path, ``<repo_root>/.spec-harness.jsonc``,
``~/.config/spec-harness/config.jsonc``, then defaults. Environment variables
(``SPEC_HARNESS_*``) override whatever the file says.
"""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Literal

from spec_harness.jsonc import loads_jsonc

CONFIG_FILENAME = ".spec-harness.jsonc"
GLOBAL_CONFIG_RELPATH = PurePosixPath(".config/spec-harness/config.jsonc")

DEFAULT_SPEC_DIR = "docs/specs"
DEFAULT_ADR_DIR = "docs/adr"
DEFAULT_HOST = "claude"
DEFAULT_RUNNER_PROVIDER = "claude-cli"
DEFAULT_TIMEOUT_SEC = 300.0
DEFAULT_LINT_RETRIES = 2
DEFAULT_REVIEW_RETRIES = 2
MODEL_ROLES: tuple[str, ...] = ("scout", "writer", "reviewer")
DEFAULT_MODELS: frozendict[str, str] = frozendict(
    {"scout": "haiku", "writer": "sonnet", "reviewer": "sonnet"}
)

VOCAB_CATEGORIES: tuple[str, ...] = (
    "forbidden_headings",
    "past_diff_phrases",
    "future_temporary_phrases",
    "decision_ghost_phrases",
    "adr_reference_phrases",
    "past_meta_verb_stems",
)
VOCAB_LANGUAGES: tuple[str, ...] = ("ja", "en")

LanguageSetting = Literal["auto", "ja", "en"]

ENV_LANGUAGE = "SPEC_HARNESS_LANGUAGE"
ENV_HOST = "SPEC_HARNESS_HOST"
ENV_RUNNER = "SPEC_HARNESS_RUNNER"
ENV_MODEL_PREFIX = "SPEC_HARNESS_MODEL_"

# Options that decide which binary runs and with which arguments. They are machine
# dependent and a trust boundary, so a repository-local config file may not set them.
MACHINE_OPTIONS: frozendict[str, str] = frozendict(
    {"cli_path": "path of the claude executable", "extra_args": "extra CLI arguments"}
)
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]/-]*")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class VocabOverride:
    """Per-language, per-category additions and removals for the Layer 1 vocabulary."""

    add: frozendict[str, tuple[str, ...]] = field(default_factory=frozendict)
    remove: frozendict[str, tuple[str, ...]] = field(default_factory=frozendict)


@dataclass(frozen=True)
class HarnessConfig:
    """Resolved, immutable configuration for one repository."""

    repo_root: Path
    spec_dir: str = DEFAULT_SPEC_DIR
    adr_dir: str = DEFAULT_ADR_DIR
    language: LanguageSetting = "auto"
    host: str = DEFAULT_HOST
    runner_provider: str = DEFAULT_RUNNER_PROVIDER
    models: frozendict[str, str] = field(default_factory=lambda: DEFAULT_MODELS)
    timeout_sec: float = DEFAULT_TIMEOUT_SEC
    runner_options: frozendict[str, object] = field(default_factory=frozendict)
    layer1_lint_retries: int = DEFAULT_LINT_RETRIES
    layer2_review_retries: int = DEFAULT_REVIEW_RETRIES
    lint_vocab_overrides: frozendict[str, VocabOverride] = field(default_factory=frozendict)
    config_path: Path | None = None

    def model(self, role: str) -> str:
        """Return the model name for ``role``; unknown roles are a configuration error."""
        selected = self.models.get(role)
        if selected:
            return selected
        fallback = DEFAULT_MODELS.get(role)
        if fallback is None:
            raise ValueError(
                f"Unknown model role {role!r}; expected one of {', '.join(MODEL_ROLES)}"
            )
        return fallback


def global_config_path() -> Path:
    """User-level config path (``~/.config/spec-harness/config.jsonc``)."""
    return Path.home() / GLOBAL_CONFIG_RELPATH


def find_config_path(repo_root: Path, explicit: Path | None = None) -> Path | None:
    """Return the config file to load, or ``None`` when only defaults apply."""
    if explicit is not None:
        if not explicit.is_file():
            raise FileNotFoundError(f"Config file not found: {explicit}")
        return explicit
    project = repo_root / CONFIG_FILENAME
    if project.is_file():
        return project
    user = global_config_path()
    if user.is_file():
        return user
    return None


def default_config(repo_root: Path) -> HarnessConfig:
    """Configuration used when no config file exists."""
    return HarnessConfig(repo_root=repo_root.resolve())


def validate_language(value: object, *, source: str) -> LanguageSetting:
    """Validate an ``auto`` / ``ja`` / ``en`` setting."""
    if value == "auto":
        return "auto"
    if value == "ja":
        return "ja"
    if value == "en":
        return "en"
    raise ValueError(f"{source} must be one of 'auto', 'ja', 'en'; got {value!r}")


def validate_model(value: object, *, name: str) -> str:
    """Validate a model alias: a non-empty token that cannot be mistaken for a CLI flag."""
    if not isinstance(value, str) or not _MODEL_NAME.fullmatch(value.strip()):
        raise ValueError(
            f"{name} must be a model alias such as 'sonnet' or 'us.anthropic.claude-...-v1:0' "
            f"(letters, digits, '.', '_', ':', '-', '/', '[', ']'); got {value!r}"
        )
    return value.strip()


def validate_rel_dir(value: object, *, name: str) -> str:
    """Validate a relative directory path and return it in normalised POSIX form."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty relative path string; got {value!r}")
    if _CONTROL_CHARS.search(value):
        raise ValueError(f"{name} must not contain control characters; got {value!r}")
    parts = [part for part in PurePosixPath(value.strip()).parts if part not in ("", ".")]
    if not parts or PurePosixPath(value.strip()).is_absolute() or ".." in parts:
        raise ValueError(f"{name} must be a relative path without '..'; got {value!r}")
    return "/".join(parts)


def load_config(
    repo_root: Path,
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> HarnessConfig:
    """Load configuration for ``repo_root`` following the documented search order."""
    root = repo_root.resolve()
    env = os.environ if environ is None else environ
    path = find_config_path(root, config_path)
    if path is None:
        config = default_config(root)
    else:
        # Only the user's own config or an explicit --config file may choose the binary.
        trusted = config_path is not None or path == global_config_path()
        data = loads_jsonc(path.read_text(encoding="utf-8"))
        config = _parse(
            data, repo_root=root, config_path=path, source=str(path), trusted_options=trusted
        )
    return _apply_env(config, env)


def render_config_template(
    *, spec_dir: str = DEFAULT_SPEC_DIR, adr_dir: str = DEFAULT_ADR_DIR, language: str = "auto"
) -> str:
    """Render a commented ``.spec-harness.jsonc`` template for ``spec-harness init``."""
    language_json = json.dumps(validate_language(language, source="language"))
    spec_dir_json = json.dumps(validate_rel_dir(spec_dir, name="spec_dir"))
    adr_dir_json = json.dumps(validate_rel_dir(adr_dir, name="adr_dir"))
    return f"""{{
  // "auto" lets the Scout detect the document language per run; "ja" or "en" forces it.
  "language": {language_json},
  "paths": {{
    "spec_dir": {spec_dir_json},
    "adr_dir": {adr_dir_json}
  }},
  "host": "{DEFAULT_HOST}",
  "runner": {{
    "provider": "{DEFAULT_RUNNER_PROVIDER}",
    "models": {{ "scout": "haiku", "writer": "sonnet", "reviewer": "sonnet" }},
    "timeout_sec": 300,
    "options": {{}}
  }},
  "retries": {{ "layer1_lint": {DEFAULT_LINT_RETRIES}, "layer2_review": {DEFAULT_REVIEW_RETRIES} }},
  "lint": {{
    // Adjust the Layer 1 vocabulary per language and category.
    // "add" extends a category, "remove" drops exact phrases from it.
    "vocab": {{
      "ja": {{ "add": {{}}, "remove": {{}} }},
      "en": {{ "add": {{}}, "remove": {{}} }}
    }}
  }}
}}
"""


def _require_str(value: object, *, name: str, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string; got {value!r}")
    return value


def _require_non_negative_int(value: object, *, name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer; got {value!r}")
    return value


def _require_positive_number(value: object, *, name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ValueError(f"{name} must be a positive number; got {value!r}")
    return float(value)


def _section(data: Mapping[str, object], key: str, *, source: str) -> dict[str, object]:
    raw = data.get(key)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{source}: '{key}' must be an object; got {type(raw).__name__}")
    return raw


def _parse(
    data: object,
    *,
    repo_root: Path,
    config_path: Path,
    source: str,
    trusted_options: bool,
) -> HarnessConfig:
    if not isinstance(data, dict):
        raise ValueError(f"{source}: top-level value must be an object")
    paths = _section(data, "paths", source=source)
    runner = _section(data, "runner", source=source)
    retries = _section(data, "retries", source=source)
    lint = _section(data, "lint", source=source)

    models: dict[str, str] = dict(DEFAULT_MODELS)
    for role, value in _section(runner, "models", source=source).items():
        if role not in MODEL_ROLES:
            raise ValueError(
                f"{source}: runner.models has unknown role {role!r}; "
                f"expected one of {', '.join(MODEL_ROLES)}"
            )
        models[role] = validate_model(value, name=f"{source}: runner.models.{role}")
    options_raw = runner.get("options", {})
    if not isinstance(options_raw, dict):
        raise ValueError(f"{source}: runner.options must be an object")
    if not trusted_options:
        for option in MACHINE_OPTIONS:
            if option in options_raw:
                raise ValueError(
                    f"{source}: runner.options.{option} ({MACHINE_OPTIONS[option]}) is only "
                    f"allowed in the user config ({global_config_path()}) or an explicit "
                    "--config file, never in a repository-local config"
                )

    return HarnessConfig(
        repo_root=repo_root,
        spec_dir=validate_rel_dir(
            paths.get("spec_dir", DEFAULT_SPEC_DIR), name=f"{source}: paths.spec_dir"
        ),
        adr_dir=validate_rel_dir(
            paths.get("adr_dir", DEFAULT_ADR_DIR), name=f"{source}: paths.adr_dir"
        ),
        language=validate_language(data.get("language", "auto"), source=f"{source}: language"),
        host=_require_str(data.get("host"), name=f"{source}: host", default=DEFAULT_HOST),
        runner_provider=_require_str(
            runner.get("provider"),
            name=f"{source}: runner.provider",
            default=DEFAULT_RUNNER_PROVIDER,
        ),
        models=frozendict(models),
        timeout_sec=_require_positive_number(
            runner.get("timeout_sec"),
            name=f"{source}: runner.timeout_sec",
            default=DEFAULT_TIMEOUT_SEC,
        ),
        runner_options=frozendict(options_raw),
        layer1_lint_retries=_require_non_negative_int(
            retries.get("layer1_lint"),
            name=f"{source}: retries.layer1_lint",
            default=DEFAULT_LINT_RETRIES,
        ),
        layer2_review_retries=_require_non_negative_int(
            retries.get("layer2_review"),
            name=f"{source}: retries.layer2_review",
            default=DEFAULT_REVIEW_RETRIES,
        ),
        lint_vocab_overrides=_parse_vocab(lint.get("vocab"), source=f"{source}: lint.vocab"),
        config_path=config_path,
    )


def _parse_vocab(raw: object, *, source: str) -> frozendict[str, VocabOverride]:
    if raw is None:
        return frozendict()
    if not isinstance(raw, dict):
        raise ValueError(f"{source} must be an object keyed by language ('ja' | 'en')")
    overrides: dict[str, VocabOverride] = {}
    for lang_key, override in raw.items():
        if lang_key not in VOCAB_LANGUAGES:
            expected = ", ".join(VOCAB_LANGUAGES)
            raise ValueError(f"{source}: unknown language {lang_key!r}; expected one of {expected}")
        if override is None:
            continue
        if not isinstance(override, dict):
            raise ValueError(f"{source}.{lang_key} must be an object with 'add' and 'remove'")
        add = _parse_vocab_side(override.get("add"), name=f"{source}.{lang_key}.add")
        remove = _parse_vocab_side(override.get("remove"), name=f"{source}.{lang_key}.remove")
        if add or remove:  # drop empty placeholders such as the init template's {}
            overrides[lang_key] = VocabOverride(add=frozendict(add), remove=frozendict(remove))
    return frozendict(overrides)


def _parse_vocab_side(raw: object, *, name: str) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{name} must be an object mapping a category to a list of phrases")
    sides: dict[str, tuple[str, ...]] = {}
    for category, items in raw.items():
        if category not in VOCAB_CATEGORIES:
            raise ValueError(
                f"{name}: unknown vocab category {category!r}. "
                f"Known categories: {', '.join(VOCAB_CATEGORIES)}"
            )
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ValueError(f"{name}.{category} must be a list of strings")
        sides[category] = tuple(items)
    return sides


def _apply_env(config: HarnessConfig, env: Mapping[str, str]) -> HarnessConfig:
    updates: dict[str, object] = {}
    if env.get(ENV_LANGUAGE):
        updates["language"] = validate_language(env[ENV_LANGUAGE], source=ENV_LANGUAGE)
    if env.get(ENV_HOST):
        updates["host"] = env[ENV_HOST]
    if env.get(ENV_RUNNER):
        updates["runner_provider"] = env[ENV_RUNNER]
    models = dict(config.models)
    for role in MODEL_ROLES:
        value = env.get(ENV_MODEL_PREFIX + role.upper())
        if value:
            models[role] = validate_model(value, name=ENV_MODEL_PREFIX + role.upper())
    updates["models"] = frozendict(models)
    return replace(config, **updates)

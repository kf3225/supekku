"""``spec-harness init``: write the project config and install the host integration.

Standard library only; this module never imports pydantic.
"""

from pathlib import Path

from spec_harness.config import (
    CONFIG_FILENAME,
    DEFAULT_ADR_DIR,
    DEFAULT_SPEC_DIR,
    render_config_template,
    validate_language,
    validate_rel_dir,
)
from spec_harness.hosts.registry import create_host
from spec_harness.persist import atomic_write_text


def run_init(
    *,
    host: str,
    global_install: bool,
    repo_root: Path,
    spec_dir: str = DEFAULT_SPEC_DIR,
    adr_dir: str = DEFAULT_ADR_DIR,
    language: str = "auto",
) -> list[Path]:
    """Create ``.spec-harness.jsonc`` (project installs only) and run the host installer.

    Returns every path that was created or updated. Validation happens before anything
    is written, so a bad ``--host`` or ``--lang`` leaves the repository untouched.
    """
    root = repo_root.resolve()
    adapter = create_host(host)
    spec = validate_rel_dir(spec_dir, name="--spec-dir")
    adr = validate_rel_dir(adr_dir, name="--adr-dir")
    lang = validate_language(language, source="--lang")
    created: list[Path] = []
    if not global_install:
        config_path = root / CONFIG_FILENAME
        if not config_path.exists():
            atomic_write_text(
                config_path, render_config_template(spec_dir=spec, adr_dir=adr, language=lang)
            )
            created.append(config_path)
    created.extend(adapter.install(repo_root=root, global_install=global_install))
    return created

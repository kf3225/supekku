"""``spec-harness`` CLI with the subcommands ``run`` / ``hook`` / ``init`` / ``lint``.

Heavy modules (pydantic, the pipeline) are bound with PEP 810 ``lazy from`` so that
``spec-harness hook`` starts fast and never loads pydantic.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from spec_harness.config import DEFAULT_ADR_DIR, DEFAULT_SPEC_DIR, HarnessConfig, load_config
lazy from spec_harness.debug import DebugRecorder
lazy from spec_harness.hook import run_hook
lazy from spec_harness.init_cmd import run_init
lazy from spec_harness.lint import format_violations, lint_spec_markdown
lazy from spec_harness.locales import (
    detect_language_offline,
    get_language_profile,
    normalize_language,
)
lazy from spec_harness.persist import persist_bundle, safe_target
lazy from spec_harness.reviewer import (
    Layer2ReviewExhaustedError,
    format_review_feedback,
    review_bundle,
)
lazy from spec_harness.runners.base import AgentRunner, RunnerError, RunnerUsage
lazy from spec_harness.runners.registry import create_runner
lazy from spec_harness.schemas import SpecBundle
lazy from spec_harness.scout import run_scout
lazy from spec_harness.writer import Layer1LintExhaustedError, resolve_language, write_bundle

type RunnerFactory = Callable[[HarnessConfig], AgentRunner]

STATUS_EXIT_CODES: frozendict[str, int] = frozendict(
    {
        "PASS": 0,
        "DRY_RUN": 0,
        "LAYER1_LINT_EXHAUSTED": 1,
        "LAYER2_REVIEW_EXHAUSTED": 1,
        "RUNNER_ERROR": 1,
        "ERROR": 2,
    }
)


def log(message: str) -> None:
    """Progress goes to stderr; stdout carries the result JSON only."""
    print(f"spec-harness: {message}", file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    """Build the argparse tree for all subcommands."""
    parser = argparse.ArgumentParser(
        prog="spec-harness",
        description="Generate design specs as Timeless Snapshots and spin ADRs off them.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Scout, write, review and persist one spec.")
    run.add_argument("--spec", required=True, help="Spec path relative to the repo root.")
    instruction = run.add_mutually_exclusive_group(required=True)
    instruction.add_argument("--instruction", help="Instruction text.")
    instruction.add_argument("--instruction-file", help="Path to a file holding the instruction.")
    run.add_argument("--hints", nargs="*", default=[], help="Extra files the Scout should read.")
    run.add_argument("--lang", choices=("auto", "ja", "en"), default=None)
    run.add_argument("--repo-root", default=".")
    run.add_argument("--config", help="Explicit path to a .spec-harness.jsonc file.")
    run.add_argument("--max-lint-retries", type=int, help="Override retries.layer1_lint.")
    run.add_argument("--max-review-retries", type=int, help="Override retries.layer2_review.")
    run.add_argument("--dry-run", action="store_true", help="Preview without writing files.")
    run.add_argument("--debug-dir", help="Write the full run trace to this directory.")

    hook = commands.add_parser("hook", help="PreToolUse hook (reads the event on stdin).")
    hook.add_argument("--host", default="claude")
    hook.add_argument("--repo-root", default=".")

    init = commands.add_parser("init", help="Create .spec-harness.jsonc and install the host.")
    init.add_argument("--host", default="claude")
    init.add_argument(
        "--global", dest="global_install", action="store_true", help="Install into ~/.claude."
    )
    init.add_argument("--repo-root", default=".")
    init.add_argument("--spec-dir", default=DEFAULT_SPEC_DIR)
    init.add_argument("--adr-dir", default=DEFAULT_ADR_DIR)
    init.add_argument("--lang", choices=("auto", "ja", "en"), default="auto")

    lint = commands.add_parser("lint", help="Run the Layer 1 lint on markdown files.")
    lint.add_argument("files", nargs="+")
    lint.add_argument("--lang", choices=("auto", "ja", "en"), default="auto")
    lint.add_argument("--repo-root", default=".")
    lint.add_argument("--config")
    return parser


def main(argv: Sequence[str] | None = None, *, runner_factory: RunnerFactory | None = None) -> int:
    """Entry point. Returns the process exit code."""
    args = build_parser().parse_args(argv)
    command: str = args.command
    if command == "run":
        return cmd_run(args, runner_factory=runner_factory)
    if command == "hook":
        return cmd_hook(args)
    try:
        if command == "init":
            return cmd_init(args)
        return cmd_lint(args)
    except (ValueError, OSError) as exc:
        print(f"spec-harness: error: {exc}", file=sys.stderr)
        return 2


def _repo_root(value: str) -> Path:
    return Path(value).resolve()


def _emit(payload: dict[str, Any], *, to_stderr: bool) -> None:
    print(
        json.dumps(payload, ensure_ascii=False, indent=2),
        file=sys.stderr if to_stderr else sys.stdout,
    )


def _read_instruction(args: argparse.Namespace) -> str:
    if args.instruction:
        text: str = args.instruction
    else:
        text = Path(args.instruction_file).read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("The instruction is empty")
    return text


def cmd_run(args: argparse.Namespace, *, runner_factory: RunnerFactory | None) -> int:
    """``spec-harness run``: exit 0 on PASS / dry-run, 1 on exhausted retries, 2 on bad input."""
    debug_dir = Path(args.debug_dir).resolve() if args.debug_dir else None
    recorder = DebugRecorder(debug_dir)
    target = str(args.spec)
    try:
        repo_root = _repo_root(args.repo_root)
        config = load_config(repo_root, config_path=Path(args.config) if args.config else None)
        spec_target = safe_target(repo_root, Path(config.spec_dir), target)
        target = spec_target.relative_to(repo_root).as_posix()
        instruction = _read_instruction(args)
        hints = [Path(hint).resolve() for hint in args.hints]
    except (ValueError, OSError) as exc:
        return _finish_run(recorder, {"status": "ERROR", "error": str(exc), "debug_dir": debug_dir})
    recorder.record_input(
        spec_path=target,
        instruction=instruction,
        hints=[str(hint) for hint in hints],
        config=config,
    )
    try:
        runner = runner_factory(config) if runner_factory is not None else create_runner(config)
    except ValueError as exc:
        return _finish_run(
            recorder,
            {"status": "ERROR", "error": str(exc), "spec_path": target, "debug_dir": debug_dir},
        )
    result = asyncio.run(
        _run_pipeline(
            runner=runner,
            config=config,
            repo_root=repo_root,
            target=target,
            instruction=instruction,
            hints=hints,
            lang_pref=args.lang,
            max_lint_retries=args.max_lint_retries,
            max_review_retries=args.max_review_retries,
            dry_run=bool(args.dry_run),
            recorder=recorder,
        )
    )
    result["debug_dir"] = debug_dir
    return _finish_run(recorder, result)


def _finish_run(recorder: DebugRecorder, result: dict[str, Any]) -> int:
    debug_dir = result.pop("debug_dir", None)
    if debug_dir is not None:
        result["debug_dir"] = str(debug_dir)
    status: str = result.get("status", "ERROR")
    exit_code = STATUS_EXIT_CODES.get(status, 1)
    if status == "ERROR":
        result.setdefault("written", [])
    recorder.record_summary(result)
    _emit(result, to_stderr=exit_code != 0)
    return exit_code


async def _run_pipeline(
    *,
    runner: AgentRunner,
    config: HarnessConfig,
    repo_root: Path,
    target: str,
    instruction: str,
    hints: Sequence[Path],
    lang_pref: str | None,
    max_lint_retries: int | None,
    max_review_retries: int | None,
    dry_run: bool,
    recorder: DebugRecorder,
) -> dict[str, Any]:
    """Scout -> (Writer -> Layer 1 lint)* -> Reviewer loop -> persist. Never writes before PASS."""
    usage = RunnerUsage()
    base: dict[str, Any] = {"spec_path": target, "written": []}
    try:
        log(f"[scout] inspecting {target}")
        scout = await run_scout(
            runner,
            repo_root=repo_root,
            config=config,
            target_spec_path=target,
            instruction=instruction,
            hints=hints,
            recorder=recorder,
        )
        usage += scout.usage
        resolved_lang = resolve_language(config, scout.report, lang_pref)
        profile = get_language_profile(resolved_lang)
        base["language"] = resolved_lang
        base["scout_document_language"] = scout.report.document_language
        log(f"[language] scout={scout.report.document_language} -> {profile.display_name}")
        review_retries = max(
            config.layer2_review_retries if max_review_retries is None else max_review_retries, 0
        )
        feedback: str | None = None
        previous_bundle: SpecBundle | None = None
        previous_label: str | None = None
        for review_round in range(1, review_retries + 2):
            log(f"[writer] round {review_round}")
            written = await write_bundle(
                runner,
                repo_root=repo_root,
                config=config,
                target_spec_path=target,
                instruction=instruction,
                scout_report=scout.report,
                profile=profile,
                hints=hints,
                previous_bundle=previous_bundle,
                previous_label=previous_label,
                review_feedback=feedback,
                review_round=review_round,
                max_lint_retries=max_lint_retries,
                recorder=recorder,
            )
            usage += written.usage
            log(f"[writer] lint clean after {written.lint_attempts} attempt(s)")
            reviewed = await review_bundle(
                runner,
                repo_root=repo_root,
                config=config,
                target_spec_path=target,
                instruction=instruction,
                bundle=written.bundle,
                profile=profile,
                review_round=review_round,
                existing_spec_content=scout.report.existing_spec_content,
                recorder=recorder,
            )
            usage += reviewed.usage
            if reviewed.review.verdict == "PASS":
                edit_log = [entry.model_dump() for entry in written.bundle.edit_log]
                recorder.record_edit_log(edit_log)
                paths = persist_bundle(
                    repo_root,
                    config,
                    target_spec_path=target,
                    spec_markdown=written.bundle.spec_markdown,
                    adrs=written.bundle.adrs,
                    dry_run=dry_run,
                )
                written_paths = [str(path) for path in paths]
                result: dict[str, Any] = {
                    **base,
                    "status": "DRY_RUN" if dry_run else "PASS",
                    "lint_attempts": written.lint_attempts,
                    "review_rounds": review_round,
                    "edit_log": edit_log,
                    "edit_log_count": len(edit_log),
                    "discarded_noise": list(written.bundle.discarded_noise),
                    "adr_slugs": [adr.slug for adr in written.bundle.adrs],
                    "usage": usage.as_dict(),
                }
                if dry_run:
                    result["planned_writes"] = written_paths
                    result["spec_preview"] = written.bundle.spec_markdown
                    result["adrs"] = [adr.model_dump(mode="json") for adr in written.bundle.adrs]
                else:
                    result["written"] = written_paths
                log(f"[done] {result['status']} -> {', '.join(written_paths)}")
                return result
            blocking = [f for f in reviewed.review.findings if f.severity == "Blocking"]
            log(f"[review] round {review_round}: FAIL ({len(blocking)} blocking)")
            feedback = format_review_feedback(reviewed.review, review_round=review_round)
            previous_bundle = written.bundle
            previous_label = written.last_label
        raise Layer2ReviewExhaustedError(review=reviewed.review, rounds=review_retries + 1)
    except Layer1LintExhaustedError as exc:
        return {
            **base,
            "status": "LAYER1_LINT_EXHAUSTED",
            "attempts": exc.attempts,
            "violations": [violation.format() for violation in exc.violations],
            "usage": usage.as_dict(),
        }
    except Layer2ReviewExhaustedError as exc:
        return {
            **base,
            "status": "LAYER2_REVIEW_EXHAUSTED",
            "review_rounds": exc.rounds,
            "findings": [finding.model_dump(mode="json") for finding in exc.review.findings],
            "usage": usage.as_dict(),
        }
    except RunnerError as exc:
        return {**base, "status": "RUNNER_ERROR", "error": str(exc), "usage": usage.as_dict()}


def cmd_hook(args: argparse.Namespace) -> int:
    """``spec-harness hook``: 0 allows, 2 blocks. Configuration problems never block."""
    try:
        return run_hook(host=args.host, repo_root=_repo_root(args.repo_root))
    except (ValueError, OSError) as exc:
        print(f"spec-harness: hook configuration error (allowing): {exc}", file=sys.stderr)
        return 1


def cmd_init(args: argparse.Namespace) -> int:
    """``spec-harness init``."""
    created = run_init(
        host=args.host,
        global_install=bool(args.global_install),
        repo_root=_repo_root(args.repo_root),
        spec_dir=args.spec_dir,
        adr_dir=args.adr_dir,
        language=args.lang,
    )
    for path in created:
        print(f"created: {path}")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    """``spec-harness lint``: exit 1 when any file has Layer 1 violations."""
    repo_root = _repo_root(args.repo_root)
    config = load_config(repo_root, config_path=Path(args.config) if args.config else None)
    lang_pref: str = args.lang
    failed = False
    for name in args.files:
        path = Path(name)
        text = path.read_text(encoding="utf-8")
        lang = (
            detect_language_offline(text) if lang_pref == "auto" else normalize_language(lang_pref)
        )
        violations = lint_spec_markdown(text, config=config, lang=lang)
        if violations:
            failed = True
            print(f"{path}: {len(violations)} violation(s) [{lang}]")
            print(format_violations(violations))
        else:
            print(f"{path}: OK [{lang}]")
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover - convenience entry point
    sys.exit(main())

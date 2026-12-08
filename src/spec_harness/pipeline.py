"""Run Scout, Writer and Reviewer. Persist the draft only after both checks pass."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

from spec_harness.config import HarnessConfig
from spec_harness.debug import DebugRecorder
from spec_harness.lint import LintViolation
from spec_harness.locales import SupportedLanguage, get_language_profile
from spec_harness.persist import AdrWrite, persist_bundle
from spec_harness.reviewer import format_review_feedback, review_bundle
from spec_harness.runners.base import AgentRunner, RunnerError, RunnerUsage
from spec_harness.schemas import ReviewResult, SpecBundle
from spec_harness.scout import run_scout
from spec_harness.writer import (
    Layer1LintExhaustedError,
    WriterResult,
    resolve_language,
    write_bundle,
)


@dataclass(frozen=True)
class _Outcome:
    spec_path: str


@dataclass(frozen=True)
class _AcceptedDraft:
    bundle: SpecBundle
    language: SupportedLanguage
    scout_language: SupportedLanguage
    lint_attempts: int
    review_rounds: int
    usage: RunnerUsage


@dataclass(frozen=True)
class PassOutcome(_Outcome):
    draft: _AcceptedDraft
    written: tuple[Path, ...]


@dataclass(frozen=True)
class DryRunOutcome(_Outcome):
    draft: _AcceptedDraft
    planned_writes: tuple[Path, ...]


@dataclass(frozen=True)
class LintExhaustedOutcome(_Outcome):
    language: SupportedLanguage
    attempts: int
    violations: tuple[LintViolation, ...]
    problems: tuple[str, ...]
    usage: RunnerUsage


@dataclass(frozen=True)
class ReviewExhaustedOutcome(_Outcome):
    language: SupportedLanguage
    review_rounds: int
    review: ReviewResult
    usage: RunnerUsage


@dataclass(frozen=True)
class RunnerErrorOutcome(_Outcome):
    language: SupportedLanguage | None
    error: str
    usage: RunnerUsage


@dataclass(frozen=True)
class InputErrorOutcome(_Outcome):
    error: str


type PipelineOutcome = (
    PassOutcome
    | DryRunOutcome
    | LintExhaustedOutcome
    | ReviewExhaustedOutcome
    | RunnerErrorOutcome
    | InputErrorOutcome
)


def _accepted_report(draft: _AcceptedDraft) -> dict[str, object]:
    bundle = draft.bundle
    return {
        "language": draft.language,
        "scout_document_language": draft.scout_language,
        "lint_attempts": draft.lint_attempts,
        "review_rounds": draft.review_rounds,
        "edit_log": [entry.model_dump(mode="json") for entry in bundle.edit_log],
        "edit_log_count": len(bundle.edit_log),
        "discarded_noise": bundle.discarded_noise,
        "adr_slugs": [adr.slug for adr in bundle.adrs],
        "usage": draft.usage.as_dict(),
    }


def outcome_report(outcome: PipelineOutcome) -> tuple[int, dict[str, object]]:
    """Return the exit code and the JSON payload for the CLI and debug summary."""
    report: dict[str, object] = {"spec_path": outcome.spec_path, "written": []}
    match outcome:
        case PassOutcome(draft=draft, written=paths):
            return 0, {
                **report,
                **_accepted_report(draft),
                "status": "PASS",
                "written": [str(path) for path in paths],
            }
        case DryRunOutcome(draft=draft, planned_writes=paths):
            return 0, {
                **report,
                **_accepted_report(draft),
                "status": "DRY_RUN",
                "planned_writes": [str(path) for path in paths],
                "spec_preview": draft.bundle.spec_markdown,
                "adrs": [adr.model_dump(mode="json") for adr in draft.bundle.adrs],
            }
        case LintExhaustedOutcome():
            return 1, {
                **report,
                "status": "LAYER1_LINT_EXHAUSTED",
                "language": outcome.language,
                "attempts": outcome.attempts,
                "violations": [violation.format() for violation in outcome.violations],
                "problems": list(outcome.problems),
                "usage": outcome.usage.as_dict(),
            }
        case ReviewExhaustedOutcome():
            return 1, {
                **report,
                "status": "LAYER2_REVIEW_EXHAUSTED",
                "language": outcome.language,
                "review_rounds": outcome.review_rounds,
                "findings": [
                    finding.model_dump(mode="json") for finding in outcome.review.findings
                ],
                "usage": outcome.usage.as_dict(),
            }
        case RunnerErrorOutcome():
            return 1, {
                **report,
                "status": "RUNNER_ERROR",
                "language": outcome.language,
                "error": outcome.error,
                "usage": outcome.usage.as_dict(),
            }
        case InputErrorOutcome():
            return 2, {**report, "status": "ERROR", "error": outcome.error}
        case _:
            assert_never(outcome)


def _persist(
    *,
    config: HarnessConfig,
    target: str,
    draft: _AcceptedDraft,
    adrs: Sequence[AdrWrite],
    dry_run: bool,
    recorder: DebugRecorder,
) -> PassOutcome | DryRunOutcome | InputErrorOutcome:
    try:
        paths = persist_bundle(
            config.repo_root,
            config,
            target_spec_path=target,
            spec_markdown=draft.bundle.spec_markdown,
            adrs=adrs,
            dry_run=dry_run,
        )
    except ValueError as exc:
        return InputErrorOutcome(spec_path=target, error=str(exc))
    if recorder.enabled:
        recorder.record_edit_log([entry.model_dump(mode="json") for entry in draft.bundle.edit_log])
    if dry_run:
        return DryRunOutcome(spec_path=target, draft=draft, planned_writes=tuple(paths))
    return PassOutcome(spec_path=target, draft=draft, written=tuple(paths))


async def run_pipeline(
    *,
    runner: AgentRunner,
    config: HarnessConfig,
    target: str,
    instruction: str,
    hints: Sequence[Path],
    lang_pref: str | None,
    max_lint_retries: int | None,
    max_review_retries: int | None,
    dry_run: bool,
    recorder: DebugRecorder,
    log: Callable[[str], None],
) -> PipelineOutcome:
    """Run the generation and review loop, returning a typed outcome for the CLI."""
    usage = RunnerUsage()
    language: SupportedLanguage | None = None
    try:
        log(f"[scout] inspecting {target}")
        scout = await run_scout(
            runner,
            repo_root=config.repo_root,
            config=config,
            target_spec_path=target,
            instruction=instruction,
            hints=hints,
            recorder=recorder,
        )
        usage += scout.usage
        language = resolve_language(config, scout.report, lang_pref)
        profile = get_language_profile(language)
        log(f"[language] scout={scout.report.document_language} -> {profile.display_name}")
        review_retries = max(
            config.layer2_review_retries if max_review_retries is None else max_review_retries, 0
        )
        feedback: str | None = None
        previous: WriterResult | None = None
        review_round = 1
        while True:
            log(f"[writer] round {review_round}")
            written = await write_bundle(
                runner,
                repo_root=config.repo_root,
                config=config,
                target_spec_path=target,
                instruction=instruction,
                scout_report=scout.report,
                profile=profile,
                hints=hints,
                previous_bundle=previous.bundle if previous else None,
                previous_label=previous.last_label if previous else None,
                review_feedback=feedback,
                review_round=review_round,
                max_lint_retries=max_lint_retries,
                recorder=recorder,
            )
            usage += written.usage
            log(f"[writer] lint clean after {written.lint_attempts} attempt(s)")
            reviewed = await review_bundle(
                runner,
                repo_root=config.repo_root,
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
                return _persist(
                    config=config,
                    target=target,
                    adrs=written.adrs,
                    draft=_AcceptedDraft(
                        bundle=written.bundle,
                        language=language,
                        scout_language=scout.report.document_language,
                        lint_attempts=written.lint_attempts,
                        review_rounds=review_round,
                        usage=usage,
                    ),
                    dry_run=dry_run,
                    recorder=recorder,
                )
            if review_round > review_retries:
                return ReviewExhaustedOutcome(
                    target, language, review_round, reviewed.review, usage
                )
            log(f"[review] round {review_round}: FAIL; returning draft to Writer")
            feedback = format_review_feedback(reviewed.review, review_round=review_round)
            previous = written
            review_round += 1
    except Layer1LintExhaustedError as exc:
        # Only the Writer raises this error, after the Scout resolves the language.
        assert language is not None
        return LintExhaustedOutcome(
            spec_path=target,
            language=language,
            attempts=exc.attempts,
            violations=tuple(exc.violations),
            problems=tuple(exc.problems),
            usage=usage + exc.usage,
        )
    except RunnerError as exc:
        return RunnerErrorOutcome(target, language, str(exc), usage)

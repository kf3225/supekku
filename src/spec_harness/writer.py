"""Writer: produce the spec bundle and self-repair until the Layer 1 lint is clean."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from spec_harness.config import HarnessConfig
from spec_harness.debug import DebugRecorder, unified_diff_text
from spec_harness.lint import LintViolation, format_violations, lint_spec_markdown
from spec_harness.locales import LanguageProfile, SupportedLanguage, normalize_language
from spec_harness.persist import AdrWrite, ExistingAdrLink, resolve_existing_adr
from spec_harness.runners.base import AgentRunner, RunnerError, RunnerUsage
from spec_harness.schemas import ScoutReport, SpecBundle

WRITER_MAX_TURNS = 5

WRITER_SYSTEM_PROMPT = """\
You are the Writer of a stateless design-specification harness. You produce a Timeless
Snapshot of the current system: what the specification is now, never how it got here.
You do not write files; you return a SpecBundle and the harness persists it.

## Output contract (SpecBundle)
- target_spec_path: copy the path from the request verbatim.
- spec_markdown: the complete new content of the design spec (the whole file).
- adrs: decisions that cannot be stated as present-tense facts (triage 3 below). Each
  ADR has title, slug (lowercase ASCII words joined by hyphens), context, decision,
  consequences, rejected_alternatives, related_specs, existing_adr_path. Return [] when
  there are none.
  - New ADR: existing_adr_path is null; the harness numbers and writes it from your text.
    Fill at least title and decision.
  - Existing ADR (listed in the request) that this spec depends on: set existing_adr_path
    to its exact path and copy its title; the other fields may stay empty. The harness
    only adds this spec to that ADR's related_specs and never rewrites its body, so do
    not re-draft it. Never invent a path that is not in the request.
- discarded_noise: everything you removed under triage 4, one short item per entry.
- edit_log: one SpecEditEntry per edit you made while producing the spec, so a human can
  review what changed and why. Record every one of them, especially when updating an
  existing spec:
  - dropped_noise: history, dates, phase plans, ADR references you deleted
    (after_target "discarded").
  - moved_to_adr: rationale or alternatives you cut out (after_target = the ADR slug).
  - strengthened_invariant: a reason you stripped from a constraint before keeping it
    (after_target = the invariant or prohibition you wrote instead).
  - rewrote_present_tense: past-tense, provisional or hedged wording you converted
    (after_target = the new sentence).
  before_excerpt quotes the original passage verbatim from the existing spec content or
  the input; reason says why the edit was necessary.
- edit_log and discarded_noise are metadata only: never paste them into spec_markdown or
  into any ADR field.

## Timeless Snapshot principles
1. Present tense only. The spec holds the current specification, structure, runtime
   cause and effect (If-Then), strong invariants, and Out of Scope. Nothing else.
2. Zero-Reference Rule: the spec never references ADRs. No ADR ids (ADR-012), no links
   to ADR files or the ADR directory, no "see ADR", no "details in a separate
   document". References flow ADR -> spec only, through related_specs in ADRs.
3. Four-way triage of every candidate sentence:
   (1) Specification or runtime causality ("On token expiration, returns 401") -> keep.
   (2) Non-obvious constraint or scope boundary -> strip the reason and restate it as a
       strong invariant or prohibition ("Lock order MUST be Table A then Table B.
       Concurrent execution is prohibited.") -> keep.
   (3) Design rationale, trade-offs, rejected alternatives -> remove from the spec and
       move into an ADR (context, decision, consequences, rejected_alternatives).
   (4) Dates, meeting names, old specs, change history, phase plans, "currently",
       "for now", "Phase 2", ADR references -> write them nowhere; list them in
       discarded_noise.
4. Clean Rewrite: write as if this were the first and only version. Remove every trace
   of history from the existing content, including history sections and noise.
5. Out of Scope is a present-tense fact: "CSV export is out of scope."

## Hard constraints (a deterministic lint rejects violations)
- No headings about change logs, revision history, decisions, roadmaps or future work.
- No ADR ids, ADR paths, "architecture decision record", or "see ADR".
- No ISO dates (2024/01/31, 2024-01-31), no "Phase 2"+ plans, no "for now",
  "temporarily", "planned", no "previously", "migrated from", "decided to".
- No past-tense decision verbs at the end of a sentence (Japanese: "〜を採用した").
- There is no lint-disable marker. Fix the text instead.

## Procedure
1. Read the request, the existing content and the Scout report.
2. Draft the spec from the facts and apply the triage to every sentence.
3. Create ADRs only for decisions that need one. If an ADR listed in the request already
   covers a decision, do not create it again; link it with existing_adr_path instead.
4. Fill edit_log: for every passage of the existing spec you deleted or rewrote, quote
   before_excerpt exactly from the original and state the reason.
5. Re-read spec_markdown against the principles and constraints, fix violations, then
   return only the SpecBundle.
"""


class Layer1LintExhaustedError(RuntimeError):
    """The Layer 1 lint or the ADR link validation still reports problems after every retry."""

    def __init__(
        self,
        *,
        violations: list[LintViolation],
        problems: list[str],
        attempts: int,
        usage: RunnerUsage,
    ) -> None:
        super().__init__(
            f"Layer 1 lint still reports {len(violations)} violation(s) and {len(problems)} "
            f"ADR problem(s) after {attempts} attempt(s)"
        )
        self.violations = violations
        self.problems = problems
        self.attempts = attempts
        self.usage = usage


@dataclass(frozen=True)
class WriterResult:
    """Clean bundle from the Writer plus cumulative usage."""

    bundle: SpecBundle
    adrs: tuple[AdrWrite, ...]
    usage: RunnerUsage
    lint_attempts: int
    last_label: str


def resolve_language(
    config: HarnessConfig, scout_report: ScoutReport, cli_lang: str | None = None
) -> SupportedLanguage:
    """CLI ``--lang`` beats the config file; ``auto`` defers to the Scout's detection."""
    for candidate in (cli_lang, config.language):
        if candidate == "ja":
            return "ja"
        if candidate == "en":
            return "en"
    return normalize_language(scout_report.document_language)


def build_writer_system_prompt(profile: LanguageProfile) -> str:
    """English skeleton + the language addendum + the explicit language instruction."""
    return (
        WRITER_SYSTEM_PROMPT.rstrip("\n")
        + "\n\n"
        + profile.writer_addendum.rstrip("\n")
        + f"\n\nWrite `spec_markdown` and `adrs` strictly in {profile.display_name} "
        + f"(`{profile.code}`).\n"
    )


def ensure_target(bundle: SpecBundle, target_spec_path: str) -> SpecBundle:
    """Force ``target_spec_path`` and (re)apply the related_specs guarantee."""
    if bundle.target_spec_path == target_spec_path:
        return bundle
    return SpecBundle.model_validate({**bundle.model_dump(), "target_spec_path": target_spec_path})


def _prepare_adrs(
    bundle: SpecBundle, *, repo_root: Path, config: HarnessConfig
) -> tuple[tuple[AdrWrite, ...], list[str]]:
    adrs: list[AdrWrite] = []
    problems: list[str] = []
    for draft in bundle.adrs:
        try:
            adr = draft.to_adr_write()
            if isinstance(adr, ExistingAdrLink):
                resolve_existing_adr(repo_root, config.adr_dir, adr.path)
        except ValueError as exc:
            problems.append(str(exc))
        else:
            adrs.append(adr)
    return tuple(adrs), problems


def build_writer_user_prompt(
    *,
    repo_root: Path,
    config: HarnessConfig,
    target_spec_path: str,
    instruction: str,
    scout_report: ScoutReport,
    hints: Sequence[Path],
    previous_spec: str | None,
    lint_violations: list[LintViolation] | None,
    adr_problems: list[str] | None,
    review_feedback: str | None,
) -> str:
    """Render the Writer user prompt; retry context is appended only when present."""
    if scout_report.existing_spec_content:
        existing = (
            "# Existing spec content (current file)\n<<<EXISTING\n"
            f"{scout_report.existing_spec_content}\nEXISTING\n"
        )
    else:
        existing = "# Existing spec content\nThe target spec does not exist yet; create it.\n"
    facts = "\n".join(f"- {fact}" for fact in scout_report.code_facts) or "- (none)"
    adrs = "\n".join(
        f"- {adr.adr_id} | {adr.title} | {adr.path} | {adr.summary}"
        for adr in scout_report.existing_related_adrs
    )
    adrs_block = (
        "# Existing ADRs related to this spec (they already record their decisions)\n"
        "To link one of them to this spec, include it in `adrs` with `existing_adr_path` set "
        "to its path; otherwise do not repeat it.\n" + adrs + "\n"
        if adrs
        else "# Existing ADRs related to this spec\n- (none)\n"
    )
    hint_lines = "\n".join(f"- {hint}" for hint in hints) or "- (none)"
    sections = [
        f"# Writer request\nRepository root: {repo_root}\nTarget spec path: {target_spec_path}\n"
        f"Spec directory: {config.spec_dir}\nADR directory: {config.adr_dir}\n",
        existing,
        "# Scout code facts\n" + facts + "\n",
        adrs_block,
        f"# Hints (files the user pointed at)\n{hint_lines}\n",
        f"# User instruction\n{instruction}\n",
    ]
    if review_feedback:
        sections.append(review_feedback.rstrip("\n") + "\n")
    if lint_violations:
        sections.append(
            "# Layer 1 lint violations in your previous draft (fix every one)\n"
            + format_violations(lint_violations)
            + "\n"
        )
    if adr_problems:
        sections.append(
            "# Problems in the ADR entries of your previous draft (fix every one)\n"
            + "\n".join(f"- {problem}" for problem in adr_problems)
            + "\n"
        )
    if previous_spec is not None:
        sections.append(f"# Your previous draft\n<<<PREVIOUS\n{previous_spec}\nPREVIOUS\n")
    sections.append(
        "Return the complete SpecBundle now (the whole spec file, not a diff). "
        "Do not create ADRs that already exist above unless the decision changed; "
        "fill edit_log for every passage you removed or rewrote."
    )
    return "\n".join(sections)


async def write_bundle(
    runner: AgentRunner,
    *,
    repo_root: Path,
    config: HarnessConfig,
    target_spec_path: str,
    instruction: str,
    scout_report: ScoutReport,
    profile: LanguageProfile,
    hints: Sequence[Path] = (),
    previous_bundle: SpecBundle | None = None,
    previous_label: str | None = None,
    review_feedback: str | None = None,
    review_round: int = 1,
    max_lint_retries: int | None = None,
    recorder: DebugRecorder | None = None,
) -> WriterResult:
    """Generate and lint-repair the bundle. Raises :class:`Layer1LintExhaustedError`.

    From review round 2 on, the Writer sees the previous round's draft next to the
    reviewer feedback.
    """
    retries = max(config.layer1_lint_retries if max_lint_retries is None else max_lint_retries, 0)
    system_prompt = build_writer_system_prompt(profile)
    usage = RunnerUsage()
    base_markdown = (
        previous_bundle.spec_markdown
        if previous_bundle is not None
        else scout_report.existing_spec_content
    )
    base_label = f"attempt:{previous_label}" if previous_label else f"existing:{target_spec_path}"
    lint_violations: list[LintViolation] | None = None
    adr_problems: list[str] | None = None
    previous_spec = previous_bundle.spec_markdown if previous_bundle is not None else None
    for attempt in range(1, retries + 2):
        label = f"r{review_round}_l{attempt}"
        user_prompt = build_writer_user_prompt(
            repo_root=repo_root,
            config=config,
            target_spec_path=target_spec_path,
            instruction=instruction,
            scout_report=scout_report,
            hints=hints,
            previous_spec=previous_spec,
            lint_violations=lint_violations,
            adr_problems=adr_problems,
            review_feedback=review_feedback,
        )
        try:
            result = await runner.run_structured(
                response_model=SpecBundle,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                model=config.model("writer"),
                read_only_tools=False,
                cwd=repo_root,
                max_turns=WRITER_MAX_TURNS,
            )
        except RunnerError as exc:
            if recorder is not None:
                recorder.record_raw(f"writer_{label}", stdout=exc.raw_stdout, stderr=exc.raw_stderr)
            raise
        if recorder is not None:
            recorder.record_raw(
                f"writer_{label}", stdout=result.raw_stdout, stderr=result.raw_stderr
            )
        bundle = ensure_target(result.output, target_spec_path)
        usage += result.usage
        violations = lint_spec_markdown(bundle.spec_markdown, config=config, lang=profile.code)
        adrs, problems = _prepare_adrs(bundle, repo_root=repo_root, config=config)
        if recorder is not None and recorder.enabled:
            diff = unified_diff_text(
                base_markdown, bundle.spec_markdown, fromfile=base_label, tofile=f"attempt:{label}"
            )
            report = "\n".join(
                part
                for part in (
                    format_violations(violations) if violations else "",
                    "\n".join(problems),
                )
                if part
            )
            recorder.record_attempt(
                label,
                spec_markdown=bundle.spec_markdown,
                bundle=bundle.model_dump(mode="json"),
                diff=diff,
                lint_report=report or None,
            )
        if not violations and not problems:
            return WriterResult(
                bundle=bundle, adrs=adrs, usage=usage, lint_attempts=attempt, last_label=label
            )
        lint_violations = violations
        adr_problems = problems
        previous_spec = bundle.spec_markdown
        base_markdown = bundle.spec_markdown
        base_label = f"attempt:{label}"
    raise Layer1LintExhaustedError(
        violations=lint_violations or [],
        problems=adr_problems or [],
        attempts=retries + 1,
        usage=usage,
    )

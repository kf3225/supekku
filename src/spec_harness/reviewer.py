"""Reviewer: Layer 2 semantic review of a spec draft."""

from dataclasses import dataclass
from pathlib import Path

from spec_harness.config import HarnessConfig
from spec_harness.debug import DebugRecorder
from spec_harness.locales import LanguageProfile
from spec_harness.runners.base import AgentRunner, RunnerError, RunnerUsage
from spec_harness.schemas import ReviewResult, SpecBundle

REVIEWER_MAX_TURNS = 5

REVIEWER_SYSTEM_PROMPT = """\
You are the Reviewer of a stateless design-specification harness. You judge whether a
spec draft is a true Timeless Snapshot. You never rewrite the draft; you report findings.

## Categories (evaluate every one)
- IMPLICIT_WHY: a sentence explains why instead of what; design rationale that belongs
  in an ADR ("because", "in order to", "〜のため" used to justify a design choice).
- IMPLICIT_TEMPORAL: a hidden timeline or provisional state ("currently", "at this
  point", "will", "yet", "Phase 2", "現時点では", "〜予定", "一旦").
- SHADOWED_ALTERNATIVE: a previous or rejected alternative is still visible ("instead of
  X", "rather than X", "〜ではなく", "no longer").
- META_REFERENCE: the document talks about itself or its history ("this document was
  updated", "as decided in the meeting", "本書の改訂").
- ADR_SEPARATION: rationale that should live in an ADR is still in the spec; an ADR that
  only restates present-tense spec facts; or an ADR reference inside the spec.
- WEAKENED_INVARIANT: a constraint stated with its reason or as advice ("We lock in this
  order because ...", "should", "〜を推奨") instead of a strong invariant or prohibition
  ("MUST", "is prohibited", "〜は禁止とする").
- SPEC_LOSS (always Blocking): when the request includes existing spec content, compare
  it with the new spec draft. A functional requirement, API or type definition, numeric
  threshold, error-handling rule or invariant that disappeared or was weakened, without
  the user instruction asking for that removal or change, is a Blocking finding. Check
  that no part of the specification was thrown away under edit_log entries with the
  action "dropped_noise".

## False-Positive Guard (never flag these)
- Present-tense runtime If-Then ("On token expiration, returns 401").
- Present-tense scope facts ("CSV export is out of scope", "is not supported").
- Strong invariants and prohibitions ("MUST", "MUST NOT", "is prohibited", "〜とする").
- Attributive past-tense modifiers in Japanese ("暗号化されたデータ").
- Frontmatter, code blocks, inline code and URLs (they are not prose).
- ADR drafts: context, consequences and rejected alternatives are expected there.
- Changes and removals the user instruction explicitly asks for: they are intentional
  specification changes, not SPEC_LOSS. Removing dates, history, phase plans and ADR
  references is required, not a loss.

## Verdict rules
- severity: "Blocking" for a real violation of the principles, "Warning" for borderline
  wording, "Info" for notes.
- verdict is "FAIL" when at least one finding is Blocking, otherwise "PASS".
- quote the exact offending snippet, explain the reason, and give suggested_fix as the
  replacement wording in the document's language.
"""


class Layer2ReviewExhaustedError(RuntimeError):
    """The reviewer still fails the draft after every round."""

    def __init__(self, *, review: ReviewResult, rounds: int) -> None:
        blocking = sum(1 for finding in review.findings if finding.severity == "Blocking")
        super().__init__(
            f"Layer 2 review still fails ({blocking} blocking) after {rounds} round(s)"
        )
        self.review = review
        self.rounds = rounds


@dataclass(frozen=True)
class ReviewerResult:
    """Review verdict plus the usage of the call that produced it."""

    review: ReviewResult
    usage: RunnerUsage


def build_reviewer_system_prompt(profile: LanguageProfile) -> str:
    """English skeleton + the language-specific reviewer addendum."""
    return (
        REVIEWER_SYSTEM_PROMPT.rstrip("\n") + "\n\n" + profile.reviewer_addendum.rstrip("\n") + "\n"
    )


def build_reviewer_user_prompt(
    *,
    repo_root: Path,
    config: HarnessConfig,
    target_spec_path: str,
    instruction: str,
    bundle: SpecBundle,
    existing_spec_content: str = "",
    review_round: int = 1,
) -> str:
    """Render the review request for ``bundle`` (SPEC_LOSS input is added when present)."""
    adrs = "\n".join(
        f"- [{adr.slug}] {adr.title}\n  decision: {adr.decision.strip()}\n"
        f"  rejected: {', '.join(adr.rejected_alternatives) or '(none)'}"
        for adr in bundle.adrs
    )
    adrs_block = adrs or "- (none)"
    sections = [
        f"# Review request (round {review_round})\n"
        f"Repository root: {repo_root}\n"
        f"Target spec path: {target_spec_path}\n"
        f"Spec directory: {config.spec_dir}\n"
        f"ADR directory: {config.adr_dir}\n",
        f"# User instruction (what the spec must cover)\n{instruction}\n",
    ]
    if existing_spec_content:
        sections.append(
            "# Existing spec content (before the rewrite; compare with the draft for SPEC_LOSS)\n"
            f"<<<EXISTING\n{existing_spec_content}\nEXISTING\n"
        )
    sections.append(f"# Spec draft\n<<<SPEC\n{bundle.spec_markdown}\nSPEC\n")
    if bundle.edit_log:
        entries = "\n".join(
            f"- {entry.action} | before: {entry.before_excerpt} | after: {entry.after_target} "
            f"| reason: {entry.reason}"
            for entry in bundle.edit_log
        )
        sections.append(
            "# Edit log (the Writer's record of removals and rewrites; "
            "check that no specification was dropped as noise)\n" + entries + "\n"
        )
    sections.append(f"# ADR drafts\n{adrs_block}\n")
    sections.append(
        "Evaluate every category against the Timeless Snapshot principles, respect the "
        "False-Positive Guard, and return the ReviewResult."
    )
    return "\n".join(sections)


def format_review_feedback(review: ReviewResult, *, review_round: int) -> str:
    """Render review findings as Writer feedback."""
    lines = [f"# Reviewer feedback (round {review_round}): address every Blocking finding"]
    for finding in review.findings:
        lines.append(
            f"- [{finding.category} / {finding.severity}] quote: {finding.quote}\n"
            f"  reason: {finding.reason}\n"
            f"  fix: {finding.suggested_fix}"
        )
    if review.summary:
        lines.append(f"Summary: {review.summary}")
    return "\n".join(lines) + "\n"


async def review_bundle(
    runner: AgentRunner,
    *,
    repo_root: Path,
    config: HarnessConfig,
    target_spec_path: str,
    instruction: str,
    bundle: SpecBundle,
    profile: LanguageProfile,
    review_round: int,
    existing_spec_content: str = "",
    recorder: DebugRecorder | None = None,
) -> ReviewerResult:
    """Review ``bundle`` and return the verdict (raw I/O goes to ``recorder``)."""
    label = f"r{review_round}"
    user_prompt = build_reviewer_user_prompt(
        repo_root=repo_root,
        config=config,
        target_spec_path=target_spec_path,
        instruction=instruction,
        bundle=bundle,
        existing_spec_content=existing_spec_content,
        review_round=review_round,
    )
    try:
        result = await runner.run_structured(
            response_model=ReviewResult,
            system_prompt=build_reviewer_system_prompt(profile),
            user_prompt=user_prompt,
            model=config.model("reviewer"),
            read_only_tools=False,
            cwd=repo_root,
            max_turns=REVIEWER_MAX_TURNS,
        )
    except RunnerError as exc:
        if recorder is not None:
            recorder.record_raw(f"reviewer_{label}", stdout=exc.raw_stdout, stderr=exc.raw_stderr)
        raise
    if recorder is not None:
        recorder.record_raw(f"reviewer_{label}", stdout=result.raw_stdout, stderr=result.raw_stderr)
        recorder.record_attempt(label, review=result.output.model_dump(mode="json"))
    return ReviewerResult(review=result.output, usage=result.usage)

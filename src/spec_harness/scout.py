"""Scout: repository, existing spec and ADR inspection plus writing-language detection."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from spec_harness.config import HarnessConfig
from spec_harness.debug import DebugRecorder
from spec_harness.runners.base import AgentRunner, RunnerError, RunnerUsage
from spec_harness.schemas import ScoutReport

SCOUT_MAX_TURNS = 14

SCOUT_SYSTEM_PROMPT = """\
You are the Scout of a stateless design-specification harness. You inspect a repository
with read-only tools and return a structured report. You never write files.

## Your job
1. Read the target spec (if it exists), the other specs in the spec directory, the ADRs
   that relate to the target, and the code the instruction points at.
2. Determine the document language of the spec (rules below).
3. Collect concrete, verifiable code facts the Writer needs.

## Language detection rules (apply in this order)
1. If the target spec exists, its body language has top priority.
2. Otherwise infer the writing language from the other specs in the spec directory and
   from the user's instruction text.
3. Japanese -> "ja". English and every other language (Korean, Chinese, European
   languages, ...) -> "en" (fall back).

## Report rules
- Use only read-only tools (Read, Grep, Glob). Do not modify anything.
- existing_spec_content: the full current markdown of the target spec, "" if it is absent.
- existing_related_adrs: ADRs whose related_specs point at the target spec, or whose
  topic overlaps the instruction.
- code_facts: short factual statements with file references, e.g.
  "src/auth/token.py: refresh() rotates the token and returns 401 on expiry".
- inspected_files: files you actually opened, relative to the repository root.
- Return only the structured ScoutReport.
"""


@dataclass(frozen=True)
class ScoutResult:
    """Scout report plus the usage of the call that produced it."""

    report: ScoutReport
    usage: RunnerUsage


def build_scout_user_prompt(
    *,
    repo_root: Path,
    config: HarnessConfig,
    target_spec_path: str,
    instruction: str,
    hints: Sequence[Path],
) -> str:
    """Render the Scout user prompt for one target."""
    target = repo_root / target_spec_path
    status = f"exists ({target.stat().st_size} bytes)" if target.is_file() else "does not exist yet"
    hint_lines = "\n".join(f"- {hint}" for hint in hints) or "- (none)"
    return f"""\
# Scout request
Repository root: {repo_root}
Spec directory: {config.spec_dir}
ADR directory: {config.adr_dir}
Target spec path: {target_spec_path}
Target status: {status}
Hints (files the user pointed at):
{hint_lines}

# User instruction
{instruction}

Inspect the target spec (if present), the other specs in the spec directory, the ADRs
that relate to the target, and the code the instruction refers to. Then return the
ScoutReport. Apply the language rules in this order:
1. If the target spec exists, its body language wins.
2. Otherwise infer the language from the other specs and from the user instruction.
3. Japanese -> "ja"; English and every other language -> "en".
"""


async def run_scout(
    runner: AgentRunner,
    *,
    repo_root: Path,
    config: HarnessConfig,
    target_spec_path: str,
    instruction: str,
    hints: Sequence[Path] = (),
    recorder: DebugRecorder | None = None,
) -> ScoutResult:
    """Inspect the repository and return the ScoutReport (raw I/O goes to ``recorder``)."""
    user_prompt = build_scout_user_prompt(
        repo_root=repo_root,
        config=config,
        target_spec_path=target_spec_path,
        instruction=instruction,
        hints=hints,
    )
    try:
        result = await runner.run_structured(
            response_model=ScoutReport,
            system_prompt=SCOUT_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model=config.model("scout"),
            read_only_tools=True,
            cwd=repo_root,
            max_turns=SCOUT_MAX_TURNS,
        )
    except RunnerError as exc:
        if recorder is not None:
            recorder.record_raw("scout", stdout=exc.raw_stdout, stderr=exc.raw_stderr)
        raise
    if recorder is not None:
        recorder.record_raw("scout", stdout=result.raw_stdout, stderr=result.raw_stderr)
        recorder.record_scout_report(result.output.model_dump(mode="json"))
    return ScoutResult(report=result.output, usage=result.usage)

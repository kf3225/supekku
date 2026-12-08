---
name: stateless-spec-writer
description: Create or update design specs under the project's spec directory as Timeless Snapshots (current-state only, no history, no ADR references) via spec-harness. Use when asked to write, update, restructure or clean up a design spec (設計書) or to record design decisions.
---

# Stateless Spec Writer

Investigation, drafting, review and writing are delegated entirely to `spec-harness run`.
Never edit spec files or ADR files by hand: a PreToolUse hook blocks direct edits to the
spec directory.

## Steps

1. Write the user's request (goal, scope, constraints, file pointers) to
   `/tmp/spec_instruction.md`.
2. Run:
   `spec-harness run --spec "<path under the spec dir>" --instruction-file /tmp/spec_instruction.md [--hints <files...>] [--lang ja|en]`
3. Read the JSON result on stdout.
   - Exit 0: `PASS` (files written) or `DRY_RUN` with `--dry-run` (preview only).
   - Exit 1: Layer 1 lint or Layer 2 review retries exhausted; nothing was written.
     Fix the instruction and run again.
   - Exit 2: configuration or path error (stderr has details).
4. Report the outcome: spec path, ADR paths, and any `discarded_noise`.
   When an existing spec was updated, summarise the main removals, ADR moves and
   invariant rewrites from the `edit_log` array of the result.
5. Add `--debug-dir <dir>` when the user wants the trace (prompts, raw outputs, diffs).

## Rules you must follow

- Do not add change logs, dates, phase plans or ADR references to a spec.
- Do not bypass the hook with shell commands; use `spec-harness run`.
- Use `spec-harness lint <files...>` for a quick deterministic check without an LLM.

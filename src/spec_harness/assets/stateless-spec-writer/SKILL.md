---
name: stateless-spec-writer
description: Create or update design specs (設計書) as Timeless Snapshots - present-state only, no history, no ADR references - with the spec-harness CLI, which also spins ADRs off automatically. Use when asked to write, update, restructure or clean up a design spec in any repository, or to record design decisions.
---

# Stateless Spec Writer

Investigation, drafting, linting, review and writing are delegated entirely to `spec-harness run`.
Never edit spec files or ADR files by hand: a spec is regenerated as a whole (Clean Rewrite) and
hand edits bypass the lint and review layers.

## 0. Prerequisites (once per machine)

- `spec-harness` on PATH: `uv tool install git+https://github.com/kf3225/supekku`
  (Python 3.15+). `uvx --from git+https://github.com/kf3225/supekku spec-harness ...` also works.
- The `claude` CLI installed and logged in, because the pipeline runs `claude -p`.

Check with `spec-harness --help`. If the CLI is missing, tell the user how to install it and stop.

## 1. Orient in the repository

- Spec directory: `paths.spec_dir` in `.spec-harness.jsonc` (default `docs/specs`).
  ADR directory: `paths.adr_dir` (default `docs/adr`).
- List the existing specs in that directory and read the target spec before writing anything.
- If the repository has neither a config file nor a spec directory, it is not set up yet.
  Offer `spec-harness init` (writes `.spec-harness.jsonc` and, for Claude Code, a hook that
  blocks direct edits to specs). Do not run it without the user's go-ahead; `run` also works
  with the default paths.

## 2. Write the instruction

Write the user's request to `/tmp/spec_instruction.md`: goal, scope, constraints, file
pointers, and anything that must not be lost from the existing spec. Keep the user's language;
the Scout detects the document language from the existing spec (Japanese -> `ja`, everything
else -> `en`).

## 3. Run

`spec-harness run --spec "<spec_dir>/<name>.md" --instruction-file /tmp/spec_instruction.md [--hints <files...>] [--lang ja|en] [--dry-run] [--debug-dir <dir>]`

- `--hints`: code or docs the Scout should read. `--dry-run`: preview without writing.
  `--debug-dir`: keep prompts, raw outputs and diffs.
- Exit 0: `PASS` (files written) or `DRY_RUN` (preview). Exit 1: lint or review retries
  exhausted, nothing written - fix the instruction and rerun. Exit 2: configuration or path
  error (details on stderr).
- The result JSON is on stdout for exit 0 and on stderr otherwise.

## 4. Report

Summarise the result: the spec path, the ADR paths in `written`, `discarded_noise`, and - when
an existing spec was updated - the main removals, ADR moves and invariant rewrites from
`edit_log`.

## Rules

- Specs hold only the present state: no change logs, dates, phase plans or ADR references.
- Never bypass the hook with shell commands; use `spec-harness run`.
- `spec-harness lint <files...>` is a quick deterministic check without an LLM.

import io
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from spec_harness import cli, hook
from spec_harness.config import CONFIG_FILENAME, HarnessConfig, default_config, load_config
from spec_harness.hook import decide, run_hook
from spec_harness.hosts.base import (
    Allow,
    Deny,
    HookResponse,
    OtherToolEvent,
    ShellCommandEvent,
    WriteFileEvent,
)
from spec_harness.hosts.claude import ClaudeHost
from spec_harness.hosts.registry import create_host


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository opted into spec-harness (project config + spec directory)."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "repo"
    root.mkdir()
    (root / CONFIG_FILENAME).write_text('{"paths": {"spec_dir": "docs/specs"}}', "utf-8")
    (root / "docs" / "specs").mkdir(parents=True)
    return root


def write_event(path: Path | str, tool: str = "Write") -> str:
    return json.dumps({"tool_name": tool, "tool_input": {"file_path": str(path)}})


def bash_event(command: str) -> str:
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})


def run(repo_root: Path, raw_input: str) -> int:
    return run_hook(host="claude", repo_root=repo_root, raw_input=raw_input)


def test_parse_hook_input_normalises_tool_names() -> None:
    host = ClaudeHost()
    event = host.parse_hook_input(write_event(Path("/x/docs/specs/a.md"), "MultiEdit"))
    assert event == WriteFileEvent(tool_name="MultiEdit", target_path="/x/docs/specs/a.md")
    bash = host.parse_hook_input(bash_event("cat foo"))
    assert bash == ShellCommandEvent(tool_name="Bash", command="cat foo")
    other = host.parse_hook_input(json.dumps({"tool_name": "Read", "tool_input": {}}))
    assert other == OtherToolEvent(tool_name="Read")
    assert host.format_deny("no").exit_code == 2
    assert host.format_allow().exit_code == 0
    with pytest.raises(ValueError):
        host.parse_hook_input("not json")


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_writes_to_spec_dir_are_blocked(
    repo: Path, tool: str, capsys: pytest.CaptureFixture[str]
) -> None:
    target = repo / "docs" / "specs" / "auth.md"
    assert run(repo, write_event(target, tool)) == 2
    stderr = capsys.readouterr().err
    assert (
        'spec-harness run --spec "docs/specs/auth.md" --instruction-file /tmp/spec_instruction.md'
        in stderr
    )
    assert run(repo, write_event("docs/specs/auth.md", tool)) == 2  # relative paths work too


def test_writes_outside_spec_dir_are_allowed(repo: Path) -> None:
    assert run(repo, write_event(repo / "README.md")) == 0
    assert run(repo, write_event(repo / "docs" / "specs" / "diagram.png")) == 0
    assert run(repo, write_event(repo / "docs" / "other.md")) == 0
    assert run(repo, write_event(repo / "docs" / "specs" / ".." / "x.md")) == 0


def test_decide_is_a_sum_type_and_uses_the_configured_spec_dir(repo: Path) -> None:
    (repo / "design").mkdir()
    config = load_config(repo)
    assert config.spec_dir == "docs/specs"
    event = WriteFileEvent(tool_name="Write", target_path=str(repo / "design" / "a.md"))
    assert decide(event, repo_root=repo, config=config) == Allow()
    custom: HarnessConfig = HarnessConfig(repo_root=repo, spec_dir="design")
    blocked = decide(event, repo_root=repo, config=custom)
    assert isinstance(blocked, Deny)
    assert blocked.target == "design/a.md"
    assert "spec-harness run" in blocked.message
    assert decide(OtherToolEvent(tool_name="Read"), repo_root=repo, config=custom) == Allow()
    assert (
        decide(
            ShellCommandEvent(tool_name="Bash", command="cat README.md"),
            repo_root=repo,
            config=custom,
        )
        == Allow()
    )


def test_harness_calls_without_writing_redirections_are_allowed(repo: Path) -> None:
    for command in (
        "spec-harness run --spec docs/specs/auth.md --instruction-file /tmp/i.md",
        "uvx --from git+https://github.com/kf3225/supekku spec-harness run "
        "--spec docs/specs/auth.md",
        "uv tool run spec-harness lint docs/specs/auth.md",
        "/usr/local/bin/spec-harness lint docs/specs/auth.md",
        "python3 -m spec_harness.cli lint docs/specs/auth.md",
        "cat /tmp/spec_instruction.md && spec-harness run --spec docs/specs/auth.md",
        "cd docs/specs && spec-harness run --spec auth.md --instruction x",
        "spec-harness run --spec docs/specs/auth.md --instruction 'returns > 100 items'",
    ):
        assert run(repo, bash_event(command)) == 0, command


def test_shell_commands_writing_into_spec_dir_are_blocked(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for command in (
        "echo hi > docs/specs/auth.md",
        "echo hi >>docs/specs/auth.md",
        "tee docs/specs/auth.md <<< x",
        "sed -i 's/a/b/' docs/specs/auth.md",
        "perl -i -pe 's/a/b/' docs/specs/auth.md",
        "mv draft.md docs/specs/auth.md",
        "cp draft.md docs/specs/auth.md",
        "python3 -c \"open('docs/specs/auth.md','w').write('x')\"",
        "python -c \"import pathlib; pathlib.Path('docs/specs/auth.md').write_text('x')\"",
        "spec-harness run --spec docs/specs/auth.md --instruction x > docs/specs/log.md",
    ):
        assert run(repo, bash_event(command)) == 2, command
        assert "spec-harness run" in capsys.readouterr().err


def test_mentioning_spec_harness_does_not_disable_the_check(repo: Path) -> None:
    for command in (
        "echo note > docs/specs/auth.md # spec-harness",
        'echo "spec-harness" > docs/specs/auth.md',
        "echo spec-harness && tee docs/specs/auth.md",
        "cat x | tee docs/specs/auth.md; spec-harness run --spec docs/specs/auth.md",
        "SOURCE=spec-harness sh -c 'echo > docs/specs/auth.md'",
        "nospec-harness run --spec docs/specs/auth.md > docs/specs/out.md",
        "spec-harnessx run --spec docs/specs/auth.md | tee docs/specs/out.md",
        "spec-harness --help # first command\ntee docs/specs/out.md",
    ):
        assert run(repo, bash_event(command)) == 2, command


def test_shell_commands_reading_or_unrelated_are_allowed(repo: Path) -> None:
    for command in (
        "cat docs/specs/auth.md",
        "ls docs/specs",
        "echo hi > README.md",
        "mv draft.md docs/other.md",
        'python -c "print(1)"',
        "cat docs/auth.md | tee summary.md",
        "cat docs/specs/auth.md > summary.md",
        "echo '>' docs/specs/auth.md",
        "echo 'Notes:\ntee docs/specs/out.md'",
    ):
        assert run(repo, bash_event(command)) == 0, command


def test_host_formats_denial(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class CustomHost(ClaudeHost):
        def format_deny(self, message: str) -> HookResponse:
            return HookResponse(exit_code=7, stdout=f"custom: {message}")

    monkeypatch.setattr(hook, "create_host", lambda _: CustomHost())
    assert run(repo, write_event("docs/specs/auth.md")) == 7
    output = capsys.readouterr()
    assert output.out.startswith("custom: Direct edits")
    assert output.err == ""


def test_other_tools_and_empty_input_are_allowed(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        run(repo, json.dumps({"tool_name": "Read", "tool_input": {"file_path": "docs/specs/a.md"}}))
        == 0
    )
    assert run(repo, "   ") == 0
    assert run(repo, "garbage") == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO(bash_event("cat docs/specs/a.md")))
    assert run_hook(host="claude", repo_root=repo) == 0


def test_repository_without_config_or_spec_dir_is_a_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / ".git").mkdir()
    config = load_config(tmp_path)
    assert config.config_path is None
    assert run(tmp_path, write_event(tmp_path / "docs" / "specs" / "a.md")) == 0
    assert run(tmp_path, bash_event("echo > docs/specs/a.md")) == 0
    (tmp_path / "docs" / "specs").mkdir(parents=True)  # spec dir alone opts in
    assert run(tmp_path, write_event(tmp_path / "docs" / "specs" / "a.md")) == 2


def test_hook_configuration_errors_never_block(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / CONFIG_FILENAME).write_text('{"language": "bogus"}', encoding="utf-8")
    with pytest.raises(ValueError, match="language"):  # run_hook itself reports the problem
        run(repo, write_event(repo / "docs" / "specs" / "a.md"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(write_event(repo / "docs" / "specs" / "a.md")))
    assert cli.main(["hook", "--repo-root", str(repo)]) == 1  # non-blocking error, never a block
    assert "hook configuration error" in capsys.readouterr().err


def test_unknown_host_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown host"):
        create_host("cursor")


def test_hook_cli_exit_code_and_message(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(write_event(repo / "docs" / "specs" / "auth.md")))
    assert cli.main(["hook", "--repo-root", str(repo)]) == 2
    assert "Direct edits to design specs are blocked" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", io.StringIO(bash_event("cat docs/specs/auth.md")))
    assert cli.main(["hook", "--repo-root", str(repo)]) == 0


def test_hook_does_not_load_pydantic(tmp_path: Path) -> None:
    """Run the hook in a fresh interpreter, both for a no-op repo and for a blocked write."""
    (tmp_path / "repo" / "docs" / "specs").mkdir(parents=True)  # spec dir alone opts in
    code = textwrap.dedent(
        """
        import json, sys
        from spec_harness import cli
        repo = sys.argv[1]
        assert cli.main(["hook", "--repo-root", repo]) == 0
        target = repo + "/docs/specs/a.md"
        event = json.dumps({"tool_name": "Write", "tool_input": {"file_path": target}})
        sys.stdin = __import__("io").StringIO(event)
        assert cli.main(["hook", "--repo-root", repo]) == 2
        loaded = sorted(m for m in sys.modules if m.startswith(("pydantic", "spec_harness")))
        assert not [m for m in loaded if m.startswith("pydantic")], loaded
        assert "spec_harness.schemas" not in sys.modules
        assert "spec_harness.runners" not in sys.modules
        assert "spec_harness.pipeline" not in sys.modules
        assert "spec_harness.cli" in sys.modules
        print("OK")
        """
    )
    env = {**os.environ, "HOME": str(tmp_path / "home")}
    proc = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "repo")],
        input="",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout
    assert default_config(tmp_path).runner_provider == "claude-cli"

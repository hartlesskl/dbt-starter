"""The shell blocks of the Fabric setup guide parse in the shells they are written for.

`docs/fabric-setup.md` shows each command that differs between shells as a ```bash block and a
```powershell block. Both were reviewed by hand only, so these tests parse them, and run none:

- `bash -n` reads every Bash block, wherever bash is installed (the gate, on Linux and macOS).
- `tests/support/parse_powershell.ps1` parses every PowerShell block with the PowerShell language
  parser, once with each PowerShell found on the path: `powershell` (Windows PowerShell 5.1, the
  shell Windows starts by default) and `pwsh` (PowerShell 7). The gate's Linux runner has pwsh 7;
  only Windows has 5.1, whose parser rejects syntax pwsh 7 accepts, so the `guide-shells` workflow
  runs this file on a Windows runner. A shell named in `GUIDE_SHELLS_REQUIRED` fails the test when
  it is missing instead of skipping it, which is how that workflow cannot pass with no parser.

Placeholders such as `<workspace-id>` become their bare names first, because both shells read `<`
as redirection. Every error names the guide line, and the line of the block's opening fence.
Each check has a fail-first broken block, and `guide_shells_workflow_problems` returns every rule
the workflow breaks, so each rule has a fail-first doctored copy.
"""

from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from conventions.test_cleanroom_workflow import PINS
from conventions.test_gate import _triggers
from support.dbt_cli import REPO_ROOT
from support.guide_shells import (
    PLACEHOLDER_RE,
    Block,
    bash_error_lines,
    fence_tag_problems,
    fenced_blocks,
    fill_placeholders,
    powershell_payload,
)

GUIDE = "docs/fabric-setup.md"
PARSE_SCRIPT = REPO_ROOT / "tests" / "support" / "parse_powershell.ps1"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "guide-shells.yml"
REQUIRED_ENV = "GUIDE_SHELLS_REQUIRED"
POWERSHELLS = ("powershell", "pwsh")
WATCHED_PATHS = (
    GUIDE,
    "tests/support/guide_shells.py",
    "tests/support/parse_powershell.ps1",
    "tests/conventions/test_guide_shells.py",
    ".github/workflows/guide-shells.yml",
)
SYNC_RUN = "uv sync --locked"
TEST_RUN = "uv run --locked pytest tests/conventions/test_guide_shells.py -q"
STEP_KINDS = ["actions/checkout", "astral-sh/setup-uv", "run", "run"]

# A list step whose blocks are indented 3 spaces, as step 6 of the guide's CI section is. The
# PowerShell block's line 7 (its second line of code) has a stray `)`; its line 6 holds
# placeholders, which parse only once they are filled.
BROKEN_POWERSHELL = """# A guide

1. Set the secret:

   ```powershell
   "<value>" | gh secret set AZURE_CLIENT_ID -R <owner>/<repo>
   Get-Content .env.fabric | ForEach-Object { $_ ) }
   ```
"""
BROKEN_BASH = """# A guide

1. Load the variables:

   ```bash
   az login --allow-no-subscriptions --tenant <tenant>
   make -s setup-fabric >> .env.fabric )
   ```
"""
# `&&` between commands is PowerShell 7 syntax; the Windows PowerShell 5.1 parser rejects it.
CHAIN_OPERATOR = """```powershell
uv sync --locked && uv run --locked demo
```
"""
Doctor = Callable[[dict], dict]


def _guide_text() -> str:
    return (REPO_ROOT / GUIDE).read_text(encoding="utf-8")


# --- the extractor ---------------------------------------------------------------------------


def test_an_indented_fence_keeps_its_guide_line_and_loses_its_indent() -> None:
    [block] = fenced_blocks(BROKEN_POWERSHELL, "powershell")
    assert block.fence_line == 5
    assert block.first_line == 6
    assert block.code.splitlines()[1] == "Get-Content .env.fabric | ForEach-Object { $_ ) }"


def test_only_blocks_of_the_named_language_are_returned() -> None:
    text = "```bash\necho a\n```\n\n```powershell\nWrite-Output a\n```\n\n```yaml\na: 1\n```\n"
    assert [block.language for block in fenced_blocks(text)] == ["bash", "powershell", "yaml"]
    assert fenced_blocks(text, "powershell") == [Block("powershell", 5, "Write-Output a\n")]


def test_a_longer_fence_closes_only_on_as_many_backticks() -> None:
    text = "````powershell\n```\nWrite-Output a\n````\n"
    assert fenced_blocks(text, "powershell") == [Block("powershell", 1, "```\nWrite-Output a\n")]


def test_each_placeholder_becomes_its_bare_name() -> None:
    code = '"<value>" | gh secret set X -R <owner>/<repo>\naz login --tenant <tenant>\n'
    assert (
        fill_placeholders(code)
        == '"value" | gh secret set X -R owner/repo\naz login --tenant tenant\n'
    )


def test_a_heredoc_and_a_redirection_are_not_placeholders() -> None:
    code = "cat > .env.fabric <<'EOF'\nsort < in.txt > out.txt\n"
    assert fill_placeholders(code) == code


def test_the_payload_is_ascii_with_the_placeholders_filled() -> None:
    blocks = fenced_blocks(BROKEN_POWERSHELL, "powershell")
    payload = powershell_payload(blocks, "docs/broken.md")
    assert payload.isascii()
    assert '"fence_line": 5' in payload
    assert '"first_line": 6' in payload
    assert not PLACEHOLDER_RE.search(payload)


# --- the guide's fences ----------------------------------------------------------------------


def test_every_shell_fence_of_the_guide_is_tagged_bash_or_powershell() -> None:
    assert fence_tag_problems(_guide_text(), GUIDE) == []


@pytest.mark.parametrize("tag", ["pwsh", "ps1", "sh", "shell", "PowerShell", ""])
def test_a_fence_the_checks_would_miss_is_reported(tag: str) -> None:
    text = f"# Guide\n\n```{tag}\nWrite-Output a\n```\n"
    problems = fence_tag_problems(text, "docs/broken.md")
    assert len(problems) == 1
    assert problems[0].startswith("docs/broken.md:3: ")


def test_every_powershell_details_block_holds_one_powershell_fence() -> None:
    """The extractor reaches every PowerShell block, the indented one in list step 6 included."""
    text = _guide_text()
    summaries = re.findall(r"^\s*<summary>PowerShell</summary>\s*$", text, flags=re.MULTILINE)
    assert len(fenced_blocks(text, "powershell")) == len(summaries)


# --- bash -n -----------------------------------------------------------------------------------


def bash_problems(text: str, path: str, bash: str) -> list[str]:
    """`bash -n` on every Bash block of `text`, one problem per block that does not parse."""
    problems = []
    for block in fenced_blocks(text, "bash"):
        result = subprocess.run(
            [bash, "-n"],
            input=fill_placeholders(block.code),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            line = (bash_error_lines(result.stderr, block) or [block.fence_line])[0]
            problems.append(
                f"{path}:{line}: in the bash block opened at line {block.fence_line}: "
                f"{result.stderr.strip()}"
            )
    return problems


@pytest.fixture
def bash() -> str:
    found = shutil.which("bash")
    if sys.platform == "win32" or found is None:
        pytest.skip("bash -n runs where bash is native; the gate runs it on Linux and macOS")
    return found


def test_every_bash_block_of_the_guide_parses(bash: str) -> None:
    text = _guide_text()
    assert fenced_blocks(text, "bash"), "the guide holds no bash block"
    assert bash_problems(text, GUIDE, bash) == []


def test_a_broken_bash_block_is_reported_at_its_guide_line(bash: str) -> None:
    [problem] = bash_problems(BROKEN_BASH, "docs/broken.md", bash)
    assert problem.startswith("docs/broken.md:7: in the bash block opened at line 5: ")


# --- the PowerShell parser -------------------------------------------------------------------


def find_powershell(name: str) -> str:
    """The path of `name`, or a skip; a failure when `GUIDE_SHELLS_REQUIRED` names it."""
    found = shutil.which(name)
    if found:
        return found
    if name in os.environ.get(REQUIRED_ENV, "").split():
        pytest.fail(f"{name} is not on the path, and {REQUIRED_ENV} requires it")
    pytest.skip(f"{name} is not installed; the guide-shells workflow parses with it on Windows")


def parse_powershell(shell: str, text: str, path: str, workdir: Path) -> tuple[int, str]:
    """Run `parse_powershell.ps1` in `shell` on the PowerShell blocks of `text`."""
    blocks_file = workdir / "blocks.json"
    blocks_file.write_text(
        powershell_payload(fenced_blocks(text, "powershell"), path), encoding="utf-8"
    )
    command = [shell, "-NoLogo", "-NoProfile", "-NonInteractive"]
    if sys.platform == "win32":
        command += ["-ExecutionPolicy", "Bypass"]
    command += ["-File", str(PARSE_SCRIPT), str(blocks_file)]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    return result.returncode, result.stdout + result.stderr


@pytest.mark.parametrize("name", POWERSHELLS)
def test_every_powershell_block_of_the_guide_parses(name: str, tmp_path: Path) -> None:
    shell = find_powershell(name)
    text = _guide_text()
    code, output = parse_powershell(shell, text, GUIDE, tmp_path)
    assert code == 0, output
    assert f"parsed {len(fenced_blocks(text, 'powershell'))} blocks with " in output, output


@pytest.mark.parametrize("name", POWERSHELLS)
def test_a_broken_powershell_block_fails_at_its_guide_line(name: str, tmp_path: Path) -> None:
    shell = find_powershell(name)
    code, output = parse_powershell(shell, BROKEN_POWERSHELL, "docs/broken.md", tmp_path)
    assert code == 1, output
    assert "docs/broken.md:7: in the PowerShell block opened at line 5: " in output, output
    assert "docs/broken.md:6:" not in output, "a filled placeholder line must parse"
    assert "parsed 1 blocks with " in output, output


@pytest.mark.parametrize(("name", "expected"), [("powershell", 1), ("pwsh", 0)])
def test_only_powershell_7_accepts_the_chain_operator(
    name: str, expected: int, tmp_path: Path
) -> None:
    """Why the Windows run matters: a block valid in pwsh 7 can fail in Windows PowerShell 5.1."""
    shell = find_powershell(name)
    code, output = parse_powershell(shell, CHAIN_OPERATOR, "docs/chain.md", tmp_path)
    assert code == expected, output


def test_a_required_powershell_that_is_missing_fails_instead_of_skipping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setenv(REQUIRED_ENV, "powershell pwsh")
    with pytest.raises(pytest.fail.Exception, match="GUIDE_SHELLS_REQUIRED requires it"):
        find_powershell("pwsh")
    monkeypatch.setenv(REQUIRED_ENV, "")
    with pytest.raises(pytest.skip.Exception):
        find_powershell("pwsh")


# --- the workflow ------------------------------------------------------------------------------


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _kind(step: dict) -> str:
    return step["uses"].split("@")[0] if "uses" in step else "run"


def guide_shells_workflow_problems(workflow: dict) -> list[str]:
    """Every rule of the guide-shells workflow that `workflow` breaks."""
    problems = []
    triggers = _triggers(workflow)
    if set(triggers) != {"pull_request", "push", "workflow_dispatch"}:
        problems.append(f"triggers are {sorted(map(str, triggers))}, not PR, push and dispatch")
    push = triggers.get("push") or {}
    if push.get("branches") != ["main"]:
        problems.append("push does not run on main only")
    for event in ("pull_request", "push"):
        paths = (triggers.get(event) or {}).get("paths") or []
        if sorted(paths) != sorted(WATCHED_PATHS):
            problems.append(f"{event} does not watch exactly the guide and the check's files")
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append("workflow permissions are not exactly contents: read")
    if list(workflow.get("jobs") or {}) != ["guide-shells"]:
        return [*problems, "the workflow must have exactly one job, guide-shells"]
    job = workflow["jobs"]["guide-shells"]
    if "permissions" in job or "if" in job:
        problems.append("the guide-shells job has permissions or a condition of its own")
    if job.get("runs-on") != "windows-latest":
        problems.append("the job does not run on windows-latest")
    if not isinstance(job.get("timeout-minutes"), int):
        problems.append("the job's timeout-minutes is not set")
    required = str((job.get("env") or {}).get(REQUIRED_ENV, "")).split()
    if sorted(required) != sorted(POWERSHELLS):
        problems.append(f"{REQUIRED_ENV} does not require both PowerShells")
    steps = job.get("steps") or []
    if [_kind(step) for step in steps] != STEP_KINDS:
        return [*problems, f"the steps are not {STEP_KINDS}"]
    pinned = [pin.split(" # ")[0] for pin in PINS]
    if [step["uses"] for step in steps[:2]] != pinned:
        problems.append("checkout and setup-uv are not the pinned SHAs")
    if (steps[0].get("with") or {}).get("persist-credentials") is not False:
        problems.append("checkout keeps the credentials")
    if [step["run"] for step in steps[2:]] != [SYNC_RUN, TEST_RUN]:
        problems.append("the run steps are not the sync and this test file")
    return problems


def test_the_workflow_breaks_no_rule() -> None:
    assert guide_shells_workflow_problems(_workflow()) == []


def test_the_workflow_uses_no_secret_and_pins_every_action() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
    for pin in PINS:
        assert pin in text
    assert len(re.findall(r"@[0-9a-f]{40} # v", text)) == len(PINS)


def test_every_watched_path_exists() -> None:
    """A rename that the paths filter does not follow would stop the workflow running."""
    for path in WATCHED_PATHS:
        assert (REPO_ROOT / path).is_file(), path


def _set(path: tuple, value: object) -> Doctor:
    def doctor(workflow: dict) -> dict:
        node = workflow
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        return workflow

    return doctor


def _trigger(event: str, key: str, value: object) -> Doctor:
    def doctor(workflow: dict) -> dict:
        _triggers(workflow)[event][key] = value
        return workflow

    return doctor


def _add_trigger(workflow: dict) -> dict:
    _triggers(workflow)["schedule"] = [{"cron": "41 6 * * 1"}]
    return workflow


def _drop_step(index: int) -> Doctor:
    def doctor(workflow: dict) -> dict:
        del workflow["jobs"]["guide-shells"]["steps"][index]
        return workflow

    return doctor


JOB = ("jobs", "guide-shells")
DOCTORS: list[tuple[str, Doctor, str]] = [
    ("schedule", _add_trigger, "not PR, push and dispatch"),
    ("push branch", _trigger("push", "branches", ["dev"]), "push does not run on main"),
    ("paths", _trigger("pull_request", "paths", [GUIDE]), "pull_request does not watch"),
    ("permissions", _set(("permissions",), {"contents": "write"}), "contents: read"),
    ("opt-in", _set((*JOB, "if"), "vars.ENABLE_X == 'true'"), "a condition of its own"),
    ("runner", _set((*JOB, "runs-on"), "ubuntu-latest"), "windows-latest"),
    ("timeout", _set((*JOB, "timeout-minutes"), None), "timeout-minutes"),
    ("required", _set((*JOB, "env", REQUIRED_ENV), "pwsh"), "require both PowerShells"),
    ("pin", _set((*JOB, "steps", 0, "uses"), "actions/checkout@v7"), "pinned SHAs"),
    ("credentials", _set((*JOB, "steps", 0, "with"), {}), "keeps the credentials"),
    ("run", _set((*JOB, "steps", 3, "run"), "uv run --locked pytest -q"), "the run steps"),
    ("steps", _drop_step(2), "the steps are not"),
]


@pytest.mark.parametrize(
    ("doctor", "expected"),
    [(doctor, expected) for _name, doctor, expected in DOCTORS],
    ids=[name for name, _doctor, _expected in DOCTORS],
)
def test_a_doctored_workflow_names_the_broken_rule(doctor: Doctor, expected: str) -> None:
    problems = guide_shells_workflow_problems(doctor(copy.deepcopy(_workflow())))
    assert any(expected in problem for problem in problems), problems

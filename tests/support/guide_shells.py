"""Read the shell blocks out of a Markdown guide, ready for a shell's parser.

The Fabric setup guide shows each command that differs between shells twice, as a ```bash fence
and a ```powershell fence. `tests/conventions/test_guide_shells.py` runs `bash -n` on every Bash
block and hands every PowerShell block to `parse_powershell.ps1`, which parses it with the
PowerShell language parser. Neither runs a block.

A fence may be indented, as it is inside a numbered list step; its lines lose that indent. A value
that belongs to the reader's tenant is written as a placeholder such as `<workspace-id>`, which
both shells would read as redirection, so each placeholder becomes its bare name (`workspace-id`)
before parsing. This module uses only the standard library.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

# An opening fence: up to any indent, three or more backticks, a language tag and maybe more info.
FENCE_RE = re.compile(r"^(?P<indent> *)(?P<ticks>`{3,})(?P<tag>[^`\s]*)(?:\s+[^`]*)?$")
PLACEHOLDER_RE = re.compile(r"<([A-Za-z][A-Za-z0-9_-]*)>")
SHELL_TAGS = ("bash", "powershell")
# Tags that mean a shell the checks would not reach: the guide names each shell by one tag only.
OTHER_SHELL_TAGS = frozenset(
    {"sh", "shell", "zsh", "console", "shell-session", "pwsh", "ps", "ps1", "posh", "psm1"}
)


@dataclass(frozen=True)
class Block:
    """One fenced block. `fence_line` is the guide line of its opening fence, counted from 1."""

    language: str
    fence_line: int
    code: str

    @property
    def first_line(self) -> int:
        """The guide line of the block's first line of code."""
        return self.fence_line + 1


def _closes(line: str, ticks: int) -> bool:
    stripped = line.strip()
    return len(stripped) >= ticks and set(stripped) == {"`"}


def _dedent(line: str, indent: int) -> str:
    """Remove up to `indent` leading spaces, as Markdown does inside an indented fence."""
    spaces = len(line) - len(line.lstrip(" "))
    return line[min(spaces, indent) :]


def fenced_blocks(text: str, language: str | None = None) -> list[Block]:
    """Every fenced block of `text`, or only those tagged `language`, in document order."""
    lines = text.splitlines()
    blocks: list[Block] = []
    index = 0
    while index < len(lines):
        match = FENCE_RE.match(lines[index])
        if not match:
            index += 1
            continue
        indent, ticks = len(match["indent"]), len(match["ticks"])
        end = index + 1
        while end < len(lines) and not _closes(lines[end], ticks):
            end += 1
        if language is None or match["tag"] == language:
            body = [_dedent(line, indent) for line in lines[index + 1 : end]]
            blocks.append(Block(match["tag"], index + 1, "".join(f"{line}\n" for line in body)))
        index = end + 1
    return blocks


def fill_placeholders(code: str) -> str:
    """Replace each `<name>` placeholder with its bare name, so a shell parses it as a word."""
    return PLACEHOLDER_RE.sub(r"\1", code)


def fence_tag_problems(text: str, path: str) -> list[str]:
    """Fences the shell checks would miss: no tag, or another name for a shell."""
    problems = []
    for block in fenced_blocks(text):
        if not block.language:
            problems.append(f"{path}:{block.fence_line}: the fence names no language")
        elif block.language.lower() in OTHER_SHELL_TAGS or (
            block.language.lower() in SHELL_TAGS and block.language not in SHELL_TAGS
        ):
            problems.append(
                f"{path}:{block.fence_line}: the fence tag {block.language!r} hides the block "
                "from the shell checks; tag a shell block bash or powershell"
            )
    return problems


def bash_error_lines(stderr: str, block: Block) -> list[int]:
    """The guide lines that `bash -n` names in `stderr` for a block it read from stdin."""
    return [block.fence_line + int(n) for n in re.findall(r"line (\d+):", stderr)]


def powershell_payload(blocks: list[Block], path: str) -> str:
    """The blocks as the JSON `parse_powershell.ps1` reads, ASCII only, placeholders filled."""
    return json.dumps(
        [
            {
                "path": path,
                "fence_line": block.fence_line,
                "first_line": block.first_line,
                "code": fill_placeholders(block.code),
            }
            for block in blocks
        ],
        ensure_ascii=True,
        indent=1,
    )

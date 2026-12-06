"""Zero-drift CI contract tests keeping Python CLI/MCP/Gates synchronized with all 7 SKILL.md files."""

from __future__ import annotations

import re
from pathlib import Path

from typer.main import get_command

from specsmith.cli import app
from specsmith.mcp_server import MCP_TOOL_NAMES

SKILLS_ROOT = Path(__file__).resolve().parents[2] / "skills"
EXPECTED_SKILL_DIRS = {
    "specsmith-orchestrator",
    "specsmith-verify-stage0",
    "specsmith-verify-stage1",
    "specsmith-verify-stage2",
    "specsmith-verify-stage3",
    "specsmith-verify-stage4",
    "specsmith-verify-stage5",
}

_CLI_CMD_RE = re.compile(r"`specsmith\s+([a-z]+)(?:\s+([a-z]+))?")
_MCP_TOOL_RE = re.compile(r"MCP:\s*`([a-z_]+)(?:\([^)]*\))?`")


def _get_registered_cli_commands() -> dict[str, set[str]]:
    click_app = get_command(app)
    commands: dict[str, set[str]] = {}
    if hasattr(click_app, "commands"):
        for name, cmd in click_app.commands.items():
            sub_names: set[str] = set()
            if hasattr(cmd, "commands"):
                sub_names = set(cmd.commands.keys())
            commands[name] = sub_names
    return commands


def test_all_seven_skills_exist_with_valid_frontmatter_and_security_guard() -> None:
    found = {p.name for p in SKILLS_ROOT.iterdir() if p.is_dir()}
    assert EXPECTED_SKILL_DIRS.issubset(found)

    for skill_name in sorted(EXPECTED_SKILL_DIRS):
        skill_file = SKILLS_ROOT / skill_name / "SKILL.md"
        assert skill_file.is_file(), f"Missing {skill_file}"
        text = skill_file.read_text(encoding="utf-8")

        # 1. Valid YAML frontmatter with matching name & description
        assert text.startswith("---\n"), f"{skill_name} missing YAML frontmatter"
        assert f"name: {skill_name}\n" in text
        assert "description:" in text

        # 2. Mandatory prompt-injection security invariant
        assert "SECURITY INVARIANT" in text, f"{skill_name} missing SECURITY INVARIANT guard"

        # 3. Thin protocol guardrail (avoid giant drifted docs)
        line_count = len(text.splitlines())
        assert line_count <= 80, f"{skill_name} is {line_count} lines; keep SKILL.md thin (<= 80 lines)"


def test_skills_reference_only_real_cli_commands_and_mcp_tools() -> None:
    cli_tree = _get_registered_cli_commands()

    for skill_name in sorted(EXPECTED_SKILL_DIRS):
        text = (SKILLS_ROOT / skill_name / "SKILL.md").read_text(encoding="utf-8")

        for top_cmd, sub_cmd in _CLI_CMD_RE.findall(text):
            assert top_cmd in cli_tree, f"{skill_name} references unknown CLI command 'specsmith {top_cmd}'"
            if cli_tree[top_cmd] and sub_cmd:
                assert sub_cmd in cli_tree[top_cmd], (
                    f"{skill_name} references unknown subcommand 'specsmith {top_cmd} {sub_cmd}'"
                )

        for tool_name in _MCP_TOOL_RE.findall(text):
            assert tool_name in MCP_TOOL_NAMES, (
                f"{skill_name} references unknown MCP tool '{tool_name}'"
            )

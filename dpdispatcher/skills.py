"""Read the public workflow guides shipped with this version of DPDispatcher."""

from __future__ import annotations

import argparse
import sys
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    if sys.version_info >= (3, 11):
        from importlib.resources.abc import Traversable
    else:
        from importlib.abc import Traversable


def skill_root() -> Traversable:
    """Locate installed resources or the adjacent development checkout."""
    bundled = files("dpdispatcher").joinpath("_skills")
    if bundled.is_dir():
        return bundled.resolve() if isinstance(bundled, Path) else bundled
    # Editable/source checkouts use the same canonical directory as the build.
    checkout = Path(__file__).resolve().parent.parent
    if (checkout / "pyproject.toml").is_file() and (checkout / "skills").is_dir():
        return checkout / "skills"
    raise ValueError("Bundled skills are missing; reinstall the package.")


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the offline skills commands on the application parser."""
    parser = subparsers.add_parser(
        "skills", help="Read bundled workflow guides offline."
    )
    actions = parser.add_subparsers(dest="skills_action", required=True)
    actions.add_parser("list", help="List available workflow guides.")
    read = actions.add_parser(
        "read", help="Read a skill or one of its reference files."
    )
    read.add_argument("name", help="Skill name from 'dpdisp skills list'.")
    read.add_argument(
        "path", nargs="?", default="SKILL.md", help="Relative reference path."
    )


def read_skill(name: str, path: str = "SKILL.md") -> str:
    """Read a public text resource without executing it or following escaping paths."""
    root = skill_root()
    if not name or name in (".", "..") or any(c in name for c in "/\\\0"):
        raise ValueError("invalid skill name")
    parts = path.split("/")
    if (
        not path
        or any(c in path for c in "\\\0:")
        or any(p in ("", ".", "..") for p in parts)
    ):
        raise ValueError("reference path must stay within the skill")
    if isinstance(root, Path):
        resolved_root = root.resolve()
        skill = (resolved_root / name).resolve()
        if skill.parent != resolved_root or not (skill / "SKILL.md").is_file():
            raise ValueError(f"unknown skill: {name}")
        target = skill
        for part in parts:
            target = target.joinpath(part).resolve()
        if not target.is_relative_to(skill) or not target.is_file():
            raise ValueError(f"unknown skill reference: {path}")
    else:
        skill = root.joinpath(name)
        if not skill.joinpath("SKILL.md").is_file():
            raise ValueError(f"unknown skill: {name}")
        target = skill
        for part in parts:
            target = target.joinpath(part)
        if not target.is_file():
            raise ValueError(f"unknown skill reference: {path}")
    try:
        return target.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("skill reference is not UTF-8 text") from exc


def run(args: argparse.Namespace) -> None:
    """Write the requested guide to stdout; report invalid references as CLI errors."""
    try:
        if args.skills_action == "list":
            root = skill_root()
            resolved_root = root.resolve() if isinstance(root, Path) else None
            for item in sorted(root.iterdir(), key=lambda entry: entry.name):
                if not item.is_dir():
                    continue
                skill_file = item.joinpath("SKILL.md")
                if resolved_root is not None and isinstance(item, Path):
                    skill = item.resolve()
                    target = (item / "SKILL.md").resolve()
                    # Match read_skill() containment so directories or escaping
                    # symlinks named SKILL.md are never advertised by `list`.
                    if (
                        skill.parent == resolved_root
                        and target.is_relative_to(skill)
                        and target.is_file()
                    ):
                        print(item.name)
                elif skill_file.is_file():
                    print(item.name)
            return
        content = read_skill(args.name, args.path)
    except (ValueError, OSError) as exc:
        print(f"dpdisp skills: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    sys.stdout.write(content)


def workflow_help(name: str) -> str:
    """Point help readers to an available, version-matched workflow guide."""
    try:
        available = skill_root().joinpath(name).joinpath("SKILL.md").is_file()
    except (ValueError, OSError):
        return ""
    if not available:
        return ""
    return f"Workflow guide (read first): dpdisp skills read {name}"

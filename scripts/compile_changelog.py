#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Compile changelog fragments from changelog/unreleased/ into a versioned release file.

Usage:
    python scripts/compile_changelog.py --version v1.2.0
    python scripts/compile_changelog.py --version v1.2.0 --dry-run
    python scripts/compile_changelog.py --version v1.2.0 --cliff-notes RELEASE_NOTES.md
    python scripts/compile_changelog.py --check

Fragment files live in changelog/unreleased/*.md (exclude TEMPLATE.md).
Each fragment has YAML frontmatter:
    ---
    type: feat|fix|docs|chore|perf|refactor|security
    scope: backend|frontend|docs|infra|...
    issue: 1234
    pr: 1235
    ---
    Description of the change.

A fragment without that frontmatter, or with another type, is refused by name (#23992):
it used to be left out of the release notes without a word. ``--check`` only looks for
such fragments; the pre-commit gate runs it on every pull request.

``issue`` and ``pr`` may be left out or zero. The pull request is then read from the merge
that brought the fragment to ``main``, or left out when that merge bundled many (#16588).

On release the compiled file is written to changelog/{version}.md and
fragments are moved to changelog/{version}/fragments/ for reference.
"""

import argparse
import re
import shutil
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
UNRELEASED_DIR = REPO_ROOT / "changelog" / "unreleased"
CHANGELOG_DIR = REPO_ROOT / "changelog"

TYPE_ORDER = ["feat", "fix", "security", "perf", "refactor", "docs", "chore"]
TYPE_LABELS = {
    "feat": "Features",
    "fix": "Bug Fixes",
    "security": "Security",
    "perf": "Performance",
    "refactor": "Refactoring",
    "docs": "Documentation",
    "chore": "Miscellaneous",
}

GITHUB_REPO = "mrveiss/AutoBot-AI"

# scripts/ is not a package; put the repo root on the path so the canonical
# front-matter parser is importable when this runs as a bare CI script (#18093).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autobot_shared.frontmatter import split_frontmatter  # noqa: E402
from autobot_shared.git_probe import run_git  # noqa: E402

#: The branch pull requests land on. A release runs on ``release``, whose own first-parent
#: history holds only promotions, so the landing merge is looked up here.
LANDING_REF = "origin/main"
_PULL_MERGE = re.compile(r"Merge pull request #([1-9]\d*) from [^/\s]+/(\S+)")
#: Branches that carry many pull requests or other branches' commits: no single PR to link.
_BUNDLE_BRANCH = re.compile(r"(?:train|vehicle|automation|release|changelog|issue-sync)(?:[-/]|$)")


class FragmentError(ValueError):
    """One or more changelog fragments that cannot be compiled (#23992)."""


def parse_fragment(path: Path) -> dict | None:
    """#18093: a NINTH front-matter variant, and `find("---", 3)` was not line-anchored.

    A `---` inside a value truncated the block: for `title: a --- b` it captured
    `'title: a'` and dropped every key after it. `split_frontmatter` requires the fence
    to be a line of its own.
    """
    text = path.read_text(encoding="utf-8").strip()
    raw, remainder = split_frontmatter(text)
    if raw is None:
        return None

    frontmatter = raw.strip()
    body = remainder.strip()

    meta: dict = {}
    for line in frontmatter.splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            meta[key.strip()] = val.strip()

    return {
        "type": meta.get("type", "chore").lower(),
        "scope": meta.get("scope", ""),
        "issue": meta.get("issue", ""),
        "pr": meta.get("pr", ""),
        "body": body,
        "file": path.name,
    }


def link_number(value: str) -> str:
    """*value* when it is a positive number; "" for an empty, all-zero or non-numeric placeholder (#16588)."""
    return value if value.isdecimal() and int(value) > 0 else ""


def _single_pull(subject: str) -> str:
    """The PR a merge subject names, or "": a ``(#N)`` suffix is an issue number here, never a PR."""
    merge = _PULL_MERGE.match(subject)
    return "" if merge is None or _BUNDLE_BRANCH.match(merge.group(2)) else merge.group(1)


def landing_pulls(repo: Path, ref: str = LANDING_REF) -> dict[str, str]:
    """``{fragment file name: PR number or ""}`` from the latest first-parent commit that added each fragment."""
    if run_git(["rev-parse", "--is-shallow-repository"], cwd=repo).stdout.strip() == "true":
        # The oldest commit of a shallow checkout reads as having added every older fragment: a wrong link for each.
        print("warning: no PR links derived, the checkout is shallow", file=sys.stderr)
        return {}
    log = run_git(
        ["log", ref, "--first-parent", "-m", "--no-renames", "--diff-filter=A", "--name-only", "--format=%x00%s"]
        + ["--", "changelog/unreleased"],
        cwd=repo,
    )
    if log.returncode:
        print(f"warning: no PR links derived, git could not read {ref}: {log.stderr.strip()}", file=sys.stderr)
        return {}
    pulls: dict[str, str] = {}
    for entry in log.stdout.split("\0")[1:]:  # newest first
        subject, *paths = entry.splitlines()
        for path in filter(None, paths):
            pulls.setdefault(Path(path).name, _single_pull(subject))
    return pulls


def fill_missing_pulls(fragments: list[dict], repo: Path) -> None:
    """Give each fragment without a real ``pr`` the one it landed with, or none."""
    unset = [f for f in fragments if not link_number(f["pr"])]
    pulls = landing_pulls(repo) if unset else {}
    for fragment in unset:
        fragment["pr"] = pulls.get(fragment["file"], "")


def fragment_line(f: dict) -> str:
    parts = []
    if f["scope"]:
        parts.append(f"*({f['scope']})* ")
    parts.append(f["body"])
    links = []
    if link_number(f["issue"]):
        links.append(f"[#{f['issue']}](https://github.com/{GITHUB_REPO}/issues/{f['issue']})")
    if link_number(f["pr"]):
        links.append(f"[#{f['pr']}](https://github.com/{GITHUB_REPO}/pull/{f['pr']})")
    if links:
        parts.append(f" ({', '.join(links)})")
    return "- " + "".join(parts)


def fragment_paths(directory: Path) -> list[Path]:
    """Every fragment file in *directory*, without the template."""
    return [path for path in sorted(directory.glob("*.md")) if path.name != "TEMPLATE.md"]


def load_fragments(directory: Path) -> list[dict]:
    """The parsed fragments of *directory*; raises :class:`FragmentError` naming every file that would be dropped."""
    fragments, problems = [], []
    for path in fragment_paths(directory):
        fragment = parse_fragment(path)
        if fragment is None:
            problems.append(f"{path.name}: no frontmatter between two '---' lines")
        elif fragment["type"] not in TYPE_ORDER:
            problems.append(f"{path.name}: unknown type '{fragment['type']}'")
        else:
            fragments.append(fragment)
    if problems:
        listed = "\n".join(f"  {problem}" for problem in problems)
        raise FragmentError(f"changelog fragments that cannot be compiled:\n{listed}\nallowed: {', '.join(TYPE_ORDER)}")
    return fragments


def highlight_lines(fragments: list[dict]) -> list[str]:
    """The release notes' Highlights section, one group per type in ``TYPE_ORDER``."""
    lines = ["### Highlights", ""]
    for type_key in TYPE_ORDER:
        group = [fragment_line(f) for f in fragments if f["type"] == type_key]
        if group:
            lines += [f"#### {TYPE_LABELS[type_key]}", "", *group, ""]
    return lines


def compile_fragments(version: str, cliff_notes: Path | None) -> str:
    fragments = load_fragments(UNRELEASED_DIR)
    fill_missing_pulls(fragments, REPO_ROOT)
    lines = [f"## [{version}] - {date.today().isoformat()}", ""]
    if fragments:
        lines += highlight_lines(fragments)

    if cliff_notes and cliff_notes.exists():
        lines.append("### Commit Log")
        lines.append("")
        cliff_text = cliff_notes.read_text(encoding="utf-8").strip()
        # Strip the version header git-cliff adds (we already have ours)
        cliff_text = re.sub(r"^## \[.*?\] - \d{4}-\d{2}-\d{2}\n", "", cliff_text).strip()
        lines.append(cliff_text)
        lines.append("")

    return "\n".join(lines)


def archive_fragments(tag: str) -> None:
    """Move the compiled fragments to ``changelog/<tag>/fragments/``."""
    paths = fragment_paths(UNRELEASED_DIR)
    if not paths:
        return
    archive = CHANGELOG_DIR / tag / "fragments"
    archive.mkdir(parents=True, exist_ok=True)
    for path in paths:
        shutil.move(str(path), str(archive / path.name))
    print(f"Archived {len(paths)} fragment(s) to {archive}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compile changelog fragments into a release file.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--version", help="Release version, e.g. v1.2.0")
    mode.add_argument("--check", action="store_true", help="Only check that every fragment can be compiled")
    parser.add_argument("--cliff-notes", type=Path, help="Path to git-cliff --latest output file")
    parser.add_argument("--dry-run", action="store_true", help="Print output without writing files")
    return parser.parse_args()


def run(args: argparse.Namespace) -> None:
    if args.check:
        print(f"{len(load_fragments(UNRELEASED_DIR))} changelog fragment(s) can be compiled")
        return
    tag = f"v{args.version.lstrip('v')}"
    content = compile_fragments(tag, args.cliff_notes)
    output_path = CHANGELOG_DIR / f"{tag}.md"
    if args.dry_run:
        print(content)
        print(f"\n[dry-run] Would write: {output_path}", file=sys.stderr)
        return
    output_path.write_text(content + "\n", encoding="utf-8")
    print(f"Written: {output_path}")
    archive_fragments(tag)


def main() -> None:
    try:
        run(parse_args())
    except FragmentError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()

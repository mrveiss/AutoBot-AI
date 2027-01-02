#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Compile changelog fragments from changelog/unreleased/ into a versioned release file.

Usage:
    python scripts/compile_changelog.py --version v1.2.0
    python scripts/compile_changelog.py --version v1.2.0 --dry-run
    python scripts/compile_changelog.py --version v1.2.0 --cliff-notes RELEASE_NOTES.md
    python scripts/compile_changelog.py --version v1.2.0 --release-body RELEASE_NOTES.md --full-notes-url URL
    python scripts/compile_changelog.py --check

Fragment files live in changelog/unreleased/*.md (exclude TEMPLATE.md).
Each fragment has YAML frontmatter:
    ---
    type: feat|fix|docs|chore|perf|refactor|security
    scope: backend|frontend|docs|infra|...
    issue: 1234
    pr: 1235
    breaking: false
    ---
    Description of the change.

``breaking: true`` marks a change that needs action on upgrade; the release page lists it first.

A fragment without that frontmatter, without a type or with another one, is refused by name (#23992):
it used to be left out of the release notes without a word. ``--check`` only looks for
such fragments; the pre-commit gate runs it on every pull request.

``issue`` and ``pr`` may be left out or zero. The pull request is then read from the merge
that brought the fragment to ``main``, or left out when that merge bundled many (#16588).

On release the compiled file is written to changelog/{version}.md and
fragments are moved to changelog/{version}/fragments/ for reference.

GitHub limits a release page's text, so ``--release-body`` writes that text separately (#18538):
breaking changes and Security first, whole entries up to the limit, and a link to the full
per-version file, which the release carries as an asset.
"""

import argparse
import itertools
import re
import shutil
import subprocess  # nosec B404  # only the exception type; the calls go through run_git
import sys
from datetime import date
from pathlib import Path

import yaml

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
#: GitHub refuses a release page text over 125,000 characters; the rest is left for the installer signature footer.
RELEASE_BODY_LIMIT = 120_000
#: How cliff.toml starts a commit-log entry that is a breaking change.
BREAKING_MARK = "- **BREAKING** "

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


def _fields(raw: str) -> dict[str, str]:
    """The frontmatter's fields, read as YAML; each value stays the text that was written, so ``0012`` is not octal."""
    try:
        root = yaml.compose(raw, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        raise FragmentError(f"frontmatter is not valid YAML: {' '.join(str(exc).split())}") from exc
    if not isinstance(root, yaml.MappingNode):
        raise FragmentError("frontmatter has no 'key: value' lines")
    fields = dict.fromkeys(("type", "scope", "issue", "pr", "breaking"), "")
    for key, value in root.value:
        if not isinstance(key, yaml.ScalarNode) or key.value not in fields:
            continue
        if not isinstance(value, yaml.ScalarNode):
            raise FragmentError(f"'{key.value}' must be a single value")
        fields[key.value] = value.value.strip()
    return fields


def parse_fragment(path: Path) -> dict[str, str]:
    """The fields and text of one fragment; raises :class:`FragmentError` with the reason it cannot be compiled.

    `split_frontmatter` requires each `---` fence to be a line of its own, so one inside a value cuts nothing (#18093).
    """
    raw, remainder = split_frontmatter(path.read_text(encoding="utf-8").strip())
    if raw is None:
        raise FragmentError("no frontmatter between two '---' lines")
    fields = _fields(raw)
    fields["type"] = fields["type"].lower()
    if not fields["type"]:
        raise FragmentError("no type")
    if fields["type"] not in TYPE_ORDER:
        raise FragmentError(f"unknown type '{fields['type']}'")
    fields["breaking"] = fields["breaking"].lower()
    if fields["breaking"] not in ("", "true", "false"):
        raise FragmentError(f"'breaking' must be true or false, not '{fields['breaking']}'")
    return {**fields, "body": remainder.strip(), "file": path.name}


def link_number(value: str) -> str:
    """*value* when it is a positive number; "" for an empty, all-zero or non-numeric placeholder (#16588)."""
    return value if value.isdecimal() and int(value) > 0 else ""


def _single_pull(subject: str) -> str:
    """The PR a merge subject names, or "": a ``(#N)`` suffix is an issue number here, never a PR."""
    merge = _PULL_MERGE.match(subject)
    return "" if merge is None or _BUNDLE_BRANCH.match(merge.group(2)) else merge.group(1)


def landing_pulls(repo: Path, ref: str = LANDING_REF) -> dict[str, str]:
    """``{fragment file name: PR number or ""}``; empty when git cannot tell in time, the links are optional."""
    try:
        return _pulls_from_history(repo, ref)
    except subprocess.TimeoutExpired as exc:
        print(f"warning: no PR links derived, git took longer than {exc.timeout} seconds", file=sys.stderr)
        return {}


def _pulls_from_history(repo: Path, ref: str) -> dict[str, str]:
    """The number for each fragment, from the latest first-parent commit that added it."""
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
        try:
            fragments.append(parse_fragment(path))
        except FragmentError as exc:
            problems.append(f"{path.name}: {exc}")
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


def release_fragments() -> list[dict]:
    """The unreleased fragments, each with the pull request it landed with where git can tell."""
    fragments = load_fragments(UNRELEASED_DIR)
    fill_missing_pulls(fragments, REPO_ROOT)
    return fragments


def read_commit_log(cliff_notes: Path | None) -> str:
    """git-cliff's notes without their version header (the caller writes its own); "" without a file."""
    if not cliff_notes or not cliff_notes.exists():
        return ""
    text = cliff_notes.read_text(encoding="utf-8").strip()
    return re.sub(r"^## \[.*?\] - \d{4}-\d{2}-\d{2}\n", "", text).strip()


def compile_fragments(version: str, cliff_notes: Path | None) -> str:
    fragments = release_fragments()
    lines = [f"## [{version}] - {date.today().isoformat()}", ""]
    if fragments:
        lines += highlight_lines(fragments)

    if cliff_notes and cliff_notes.exists():
        lines += ["### Commit Log", "", read_commit_log(cliff_notes), ""]

    # Exactly one newline at the end: the end-of-file-fixer hook refuses a trailing blank line (#19535).
    return "\n".join(lines).rstrip() + "\n"


def commit_entries(log: str) -> list[tuple[tuple[str, ...], str]]:
    """``(headings above, entry)`` for each bullet of the commit log, its group heading one level down."""
    entries: list[tuple[tuple[str, ...], str]] = []
    group: tuple[str, ...] = ()
    for line in filter(str.strip, log.splitlines()):
        if line.startswith("### "):
            group = (f"#{line}",)
        elif line.startswith("- "):
            entries.append((group, line))
        elif entries:
            entries[-1] = (entries[-1][0], f"{entries[-1][1]}\n{line}")
    return entries


def release_entries(fragments: list[dict], log: str) -> list[tuple[tuple[str, ...], str]]:
    """Everything the release page may show, in the order it is cut from the end."""
    commits = commit_entries(log)
    breaking = [fragment_line(f) for f in fragments if f["breaking"] == "true"]
    breaking += [text for _, text in commits if text.startswith(BREAKING_MARK)]
    rest = [f for f in fragments if f["breaking"] != "true"]
    entries = [(("### Breaking changes",), text) for text in breaking]
    entries += [(("### Security",), fragment_line(f)) for f in rest if f["type"] == "security"]
    for key in (key for key in TYPE_ORDER if key != "security"):
        headings = ("### Highlights", f"#### {TYPE_LABELS[key]}")
        entries += [(headings, fragment_line(f)) for f in rest if f["type"] == key]
    entries += [(("### Commit Log", *group), text) for group, text in commits if not text.startswith(BREAKING_MARK)]
    return entries


def _entry_chunk(above: tuple[str, ...], headings: tuple[str, ...], text: str) -> str:
    """*text* preceded by those of its headings that the entry before it did not already open."""
    same = sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], zip(above, headings)))
    opened = "".join(f"{heading}\n\n" for heading in headings[same:])
    return f"\n{opened}{text}\n" if opened else f"{text}\n"


def _cut_note(left: int, url: str) -> str:
    return f"\n_This page stops here: {left} more entries are in [the full list]({url})._\n"


def release_body(tag: str, cliff_notes: Path | None, url: str) -> str:
    """The release page text: whole entries only, never longer than ``RELEASE_BODY_LIMIT`` (#18538).

    *url* is where the full per-version file is published; the workflow names it next to the asset.
    """
    entries = release_entries(release_fragments(), read_commit_log(cliff_notes))
    head = f"## [{tag}] - {date.today().isoformat()}\n\nEvery change in this release: [full list]({url})\n"
    used = len(head) + len(_cut_note(len(entries), url))
    chunks: list[str] = []
    above: tuple[str, ...] = ()
    for headings, text in entries:
        chunk = _entry_chunk(above, headings, text)
        if used + len(chunk) > RELEASE_BODY_LIMIT:
            chunks.append(_cut_note(len(entries) - len(chunks), url))
            break
        chunks.append(chunk)
        used, above = used + len(chunk), headings
    return head + "".join(chunks)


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
    parser.add_argument("--cliff-notes", type=Path, help="Path to git-cliff's notes for the release range")
    parser.add_argument("--release-body", type=Path, help="Where to write the length-limited release page text")
    parser.add_argument("--full-notes-url", help="Where the full file is published; --release-body links to it")
    parser.add_argument("--dry-run", action="store_true", help="Print output without writing files")
    args = parser.parse_args()
    if args.release_body and not args.full_notes_url:
        parser.error("--release-body needs --full-notes-url")
    return args


def run(args: argparse.Namespace) -> None:
    if args.check:
        print(f"{len(load_fragments(UNRELEASED_DIR))} changelog fragment(s) can be compiled")
        return
    tag = f"v{args.version.lstrip('v')}"
    content = compile_fragments(tag, args.cliff_notes)
    # Built before anything is written: it may replace the notes file it reads, and it needs the fragments in place.
    body = release_body(tag, args.cliff_notes, args.full_notes_url) if args.release_body else None
    output_path = CHANGELOG_DIR / f"{tag}.md"
    if args.dry_run:
        print(content, end="")
        print(f"\n[dry-run] Would write: {output_path}", file=sys.stderr)
        return
    output_path.write_text(content, encoding="utf-8")
    print(f"Written: {output_path}")
    if body is not None:
        args.release_body.write_text(body, encoding="utf-8")
        print(f"Written: {args.release_body} ({len(body)} characters)")
    archive_fragments(tag)


def main() -> None:
    try:
        run(parse_args())
    except FragmentError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()

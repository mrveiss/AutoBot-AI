#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Render docs/developer/ENV_VARS.md with the AUTOBOT_* env-var reference table filled in.

Reads the registry from autobot_shared/env_registry.py, builds a sorted
Markdown table, and fills the section bounded by the markers below in the
rendered output. The committed file carries only a pointer there (#19674): the
table is derived, so committing it made every env-var PR conflict. The docs
build (scripts/ci/build_wiki.py) calls render_env_doc().

    <!-- BEGIN_AUTOGEN_ENV_DOCS -->
    <!-- END_AUTOGEN_ENV_DOCS -->

The table has its own file and no count line. A count every env-var PR rewrote,
in a rules doc every PR touches, made any two such PRs conflict (#16317).

Run from the repository root to view the full document:

    python3 pipeline-scripts/generate_env_docs.py            # to stdout
    python3 pipeline-scripts/generate_env_docs.py --out F    # to a file

Exits 0 on success, 1 on error.
"""

import argparse
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Bootstrap: allow running from repo root without installing the package.
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from autobot_shared.env_registry import REGISTRY, EnvVarSpec  # noqa: E402
from autobot_shared.env_unknown_keys import refuse_notice  # noqa: E402

DOCS_PATH = REPO_ROOT / "docs" / "developer" / "ENV_VARS.md"

BEGIN_MARKER = "<!-- BEGIN_AUTOGEN_ENV_DOCS -->"
END_MARKER = "<!-- END_AUTOGEN_ENV_DOCS -->"


def _format_type(spec: EnvVarSpec) -> str:
    return spec.type.__name__


def _format_default(spec: EnvVarSpec) -> str:
    if spec.default is None:
        return "*(none)*"
    if spec.type is bool:
        return str(spec.default).lower()
    if spec.type is str and spec.default == "":
        return '`""`'
    return f"`{spec.default!r}`"


def _format_range(spec: EnvVarSpec) -> str:
    if spec.range is None:
        return ""
    lo, hi = spec.range
    return f" Range: {lo}–{hi}."


def _format_choices(spec: EnvVarSpec) -> str:
    return "" if spec.choices is None else " One of: " + ", ".join(f"`{c}`" for c in spec.choices) + "."


def build_table(registry: dict) -> str:
    """Return the Markdown table string (without surrounding markers)."""
    rows = []
    for name in sorted(registry):
        spec = registry[name]
        desc = spec.description.replace("|", "\\|")
        desc += _format_range(spec) + _format_choices(spec)
        row = f"| `{name}` | {spec.component} | {_format_type(spec)} " f"| {_format_default(spec)} | {desc} |"
        rows.append(row)

    header = "| Name | Component | Type | Default | Description |\n" "|---|---|---|---|---|"
    table_body = "\n".join(rows)
    return f"{refuse_notice()}\n\n{header}\n{table_body}\n"


def render_docs(original: str, table: str) -> str:
    """Return *original* with the section between the markers replaced by *table*."""
    begin_idx = original.find(BEGIN_MARKER)
    end_idx = original.find(END_MARKER)

    if begin_idx == -1 or end_idx == -1:
        raise ValueError(
            f"Magic markers not found in {DOCS_PATH}. "
            f"Add '<!-- BEGIN_AUTOGEN_ENV_DOCS -->' and '<!-- END_AUTOGEN_ENV_DOCS -->'."
        )
    if begin_idx >= end_idx:
        raise ValueError("BEGIN marker must appear before END marker.")

    return original[: begin_idx + len(BEGIN_MARKER)] + "\n" + table + original[end_idx:]


def render_env_doc(original: str | None = None) -> str:
    """Return the full ENV_VARS.md with the registry table filled in; the committed file is never written."""
    if original is None:
        original = DOCS_PATH.read_text(encoding="utf-8")
    return render_docs(original, build_table(REGISTRY))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write the rendered document here instead of stdout")
    args = parser.parse_args(argv)

    if not DOCS_PATH.exists():
        # CLI tool: stdout/stderr is its interface (#1082 allows `# noqa: print` here).
        print(f"ERROR: {DOCS_PATH} not found.", file=sys.stderr)  # noqa: print
        return 1

    if not REGISTRY:
        print("ERROR: REGISTRY is empty — nothing to generate.", file=sys.stderr)  # noqa: print
        return 1

    try:
        rendered = render_env_doc()
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)  # noqa: print
        return 1

    if args.out is None:
        sys.stdout.write(rendered)  # noqa: print
        return 0
    args.out.write_text(rendered, encoding="utf-8")
    print(f"Generated env-var docs for {len(REGISTRY)} variables into {args.out}", file=sys.stderr)  # noqa: print
    return 0


if __name__ == "__main__":
    sys.exit(main())

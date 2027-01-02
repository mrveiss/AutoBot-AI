# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A throwaway project with one source checkout in it, for the path route tests (#12358)."""

from dataclasses import dataclass
from pathlib import Path

from autobot_shared.security import path_validator


@dataclass
class CheckoutTree:
    """The paths a route test asks for."""

    project: Path
    allowed: Path
    checkout: Path
    private: Path
    outside: Path

    @property
    def refused(self) -> list[str]:
        """Ways of naming a file a project route must not open."""
        return [
            str(self.private),
            str(self.outside),
            str(self.project / "src" / ".." / "data" / "code-sources" / "other" / "private.py"),
            str(self.project / "src" / ".." / ".." / "outside" / "outside.py"),
            str(self.project / "src" / "to_checkout" / "private.py"),
            str(self.project / "src" / "to_outside" / "outside.py"),
        ]


def build_checkout_tree(tmp_path: Path, monkeypatch) -> CheckoutTree:
    """Build the project under *tmp_path* and make it the project root the path validator reads."""
    project = tmp_path.resolve() / "project"
    source = project / "src"
    checkout = project / "data" / "code-sources" / "other"
    outside = tmp_path.resolve() / "outside"
    for directory in (source, checkout, outside):
        directory.mkdir(parents=True)
    allowed, private, foreign = source / "allowed.py", checkout / "private.py", outside / "outside.py"
    for file in (allowed, private, foreign):
        file.write_text("def f():\n    return 1\n", encoding="utf-8")
    (source / "to_checkout").symlink_to(checkout)
    (source / "to_outside").symlink_to(outside)
    monkeypatch.setattr(path_validator, "project_root", lambda: project)
    monkeypatch.setattr(path_validator, "PROJECT_ALLOWED_ROOTS", (str(project),))
    return CheckoutTree(project, allowed, checkout, private, foreign)

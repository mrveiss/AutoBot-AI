# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A symlinked company directory must not widen the storage root (#18846)."""

import uuid

import pytest

from llc.storage_root import company_confined_path


def test_normal_company_dir_accepts_a_file_inside_it(tmp_path):
    root = tmp_path / "root"
    company = uuid.uuid4()
    (root / str(company)).mkdir(parents=True)
    f = root / str(company) / "a.txt"
    f.write_text("x", encoding="utf-8")
    assert company_confined_path(str(f), company, root) == f.resolve()


def test_symlinked_company_dir_pointing_outside_root_is_refused(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("x", encoding="utf-8")
    company = uuid.uuid4()
    (root / str(company)).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        company_confined_path(str(secret), company, root)
    with pytest.raises(ValueError):
        company_confined_path(str(root / str(company) / "secret.txt"), company, root)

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


def test_upload_path_through_symlinked_company_dir_outside_root_is_refused(tmp_path, monkeypatch):
    from llc.services import attachment_service as svc  # noqa: PLC0415

    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    company = uuid.uuid4()
    (root / str(company)).symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(svc, "_resolve_storage_root", lambda: root)
    with pytest.raises(ValueError):
        svc._storage_path(str(company), str(uuid.uuid4()), str(uuid.uuid4()), "a.txt")


def _link_file(root, company, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("x", encoding="utf-8")
    (root / str(company) / "link.txt").symlink_to(secret)
    return str(root / str(company) / "link.txt")


def _link_subdir(root, company, tmp_path):
    outside = tmp_path / "outdir"
    outside.mkdir()
    (outside / "f.txt").write_text("x", encoding="utf-8")
    (root / str(company) / "sub").symlink_to(outside, target_is_directory=True)
    return str(root / str(company) / "sub" / "f.txt")


def _dotdot(root, company, tmp_path):
    return str(root / str(company) / ".." / "other.txt")


def _sibling_prefix(root, company, tmp_path):
    sibling = tmp_path / "root2" / str(company)
    sibling.mkdir(parents=True)
    (sibling / "f.txt").write_text("x", encoding="utf-8")
    return str(sibling / "f.txt")


@pytest.mark.parametrize("make", [_link_file, _link_subdir, _dotdot, _sibling_prefix])
def test_escapes_inside_a_normal_company_dir_are_refused(tmp_path, make):
    root = tmp_path / "root"
    company = uuid.uuid4()
    (root / str(company)).mkdir(parents=True)
    with pytest.raises(ValueError):
        company_confined_path(make(root, company, tmp_path), company, root)

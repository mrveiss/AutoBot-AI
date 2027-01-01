# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The stages run after one another, each on the real output of the one before (#24319).

Every stage had its own tests and they passed while the pipeline did not work, because each test wrote its input by
hand in the shape its own stage expected.
"""

import copy
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import file_issues
import generate_report
import pytest
import verify_claims
from extract_claims import ClaimExtractor
from verifiers.base import search_tracked

from autobot_shared.isolated_git import git, make_repo

_PATTERNS = Path(__file__).parent / "patterns"

_README = """# Demo

- `GET /api/chat/list` returns the **chats**
- `POST /api/ghost/run` starts a ghost
- `PUT /api/gone/item` replaces an item
- `DELETE /api/new/thing` removes a thing
"""

_CLAIMS = [
    ("chat-list", "GET /api/chat/list returns the chats", "wired"),
    ("ghost-run", "POST /api/ghost/run starts a ghost", "broken"),
    ("gone-item", "PUT /api/gone/item replaces an item", "wired"),
    ("removed-doc", "GET /api/old/doc was documented once", "partial"),
]


def _claim(claim_id: str, text: str, status: str) -> dict:
    return {
        "id": claim_id,
        "capability": f"Capability {claim_id}",
        "claim": text,
        "source": {"file": "README.md", "line": 1},
        "evidence": [{"kind": "endpoint", "file": "app.py", "line": 1}],
        "status": status,
        "notes": f"checked by hand: {claim_id}",
    }


@pytest.fixture
def repo(tmp_path):
    """A git repository with one document, one route and an inventory whose summary is out of date."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text(_README, encoding="utf-8")
    (tmp_path / "app.py").write_text('ROUTES = ["/api/chat/list"]\n', encoding="utf-8")
    inventory = {
        "meta": {"generated_at": "2026-05-26", "schema_version": "1"},
        "summary": {"total": 1, "wired": 1, "partial": 0, "broken": 0},
        "claims": [_claim(*row) for row in _CLAIMS],
    }
    inventory["claims"][0]["discovery_issue"] = "https://github.com/example/demo/issues/1"
    file_issues.save_inventory(inventory, tmp_path / "docs/verification-inventory.json")
    make_repo(tmp_path)
    git(tmp_path, "add", ".")
    return tmp_path


def _extract(repo: Path) -> Path:
    extractor = ClaimExtractor(_PATTERNS, repo)
    output = repo / "extracted-claims.json"
    extractor.save_claims(extractor.deduplicate_claims(extractor.extract_all(repo)), output)
    return output


def _verify(repo: Path, monkeypatch) -> dict:
    """Run extract and verify the way the command line does, and return the review file."""
    monkeypatch.chdir(repo)
    argv = ["verify_claims.py", str(_extract(repo)), "--review", "claims-review.json"]
    monkeypatch.setattr("sys.argv", argv)
    assert verify_claims.main() == 0
    return json.loads((repo / "claims-review.json").read_text(encoding="utf-8"))


def _inventory(repo: Path) -> dict:
    return file_issues.load_inventory(repo / "docs/verification-inventory.json")


def test_verify_keeps_everything_a_person_recorded(repo, monkeypatch):
    """Only the source lines and the summary may differ after a run."""
    expected = copy.deepcopy(_inventory(repo))
    for claim, line in zip(expected["claims"], (3, 4, 5, 1)):
        claim["source"]["line"] = line
    expected["summary"] = {"total": 4, "wired": 2, "partial": 1, "broken": 1}

    _verify(repo, monkeypatch)

    assert _inventory(repo) == expected


def test_the_review_lists_what_a_person_has_to_decide(repo, monkeypatch):
    review = _verify(repo, monkeypatch)

    disagreements = {item["id"]: (item["recorded_status"], item["found"]["status"]) for item in review["disagreements"]}
    assert disagreements == {"gone-item": ("wired", "broken"), "removed-doc": ("partial", "broken")}
    assert [item["id"] for item in review["source_missing"]] == ["removed-doc"]
    assert review["not_checked"] == []
    assert [item["claim"] for item in review["candidates"]] == ["- `DELETE /api/new/thing` removes a thing"]


def test_the_verifiers_read_what_the_extractor_writes(repo):
    """Extracted claims used to reach the verifiers without a text they could read, so none was ever checked."""
    (repo / "app.py").write_text("class ChatService:\n    routes = ['x', \"/api/chat/list\"]\n", encoding="utf-8")
    (repo / "README.md").write_text(
        "`GET /api/chat/list` lists\n\nThe ChatService class supports live replies\n", encoding="utf-8"
    )
    claims = verify_claims.load_claims(str(_extract(repo)))
    verifier = verify_claims.ClaimsVerifier(str(repo))

    assert [claim["source"]["line"] for claim in claims] == [1, 3]
    assert claims[1]["category"] == "features"
    assert [verifier.verify_claim(claim).to_dict()["status"] for claim in claims] == ["wired", "wired"]


def test_the_report_and_the_filing_read_the_verified_inventory(repo, monkeypatch, capsys):
    """The ghost claim is filed; the new claim, which nobody added to the inventory, is not."""
    _verify(repo, monkeypatch)
    monkeypatch.setattr("sys.argv", ["generate_report.py"])
    generate_report.main()
    report = (repo / "docs/verification.md").read_text(encoding="utf-8")
    assert "| **Total** | **4** |" in report
    assert "Capability ghost-run" in report

    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["file_issues.py", "--repo", "example/demo", "--dry-run"])
    with patch("file_issues.check_duplicate_issue", return_value=None):
        assert file_issues.main() == 0
    titles = [line.strip() for line in capsys.readouterr().out.splitlines() if "Title:" in line]
    assert titles == ["Title: discovery(docs): POST /api/ghost/run starts a ghost not verified"]


def test_the_report_counts_the_statuses_a_person_edited_after_the_check(repo, monkeypatch):
    _verify(repo, monkeypatch)
    inventory = _inventory(repo)
    inventory["claims"][1]["status"] = "wired"
    file_issues.save_inventory(inventory, repo / "docs/verification-inventory.json")

    monkeypatch.setattr("sys.argv", ["generate_report.py"])
    generate_report.main()

    report = (repo / "docs/verification.md").read_text(encoding="utf-8")
    assert "| ✅ wired | 3 |" in report


def test_a_config_value_inside_a_longer_one_is_not_found(repo):
    (repo / "config.yaml").write_text("workers: 40\n", encoding="utf-8")
    git(repo, "add", ".")
    verifier = verify_claims.ConfigVerifier(str(repo))

    assert verifier._search_config("workers", "4") is None
    assert verifier._search_config("workers", "40") is not None


def test_a_search_that_was_killed_is_not_an_answer():
    killed = MagicMock(returncode=-9, stdout="", stderr="")
    with patch("verifiers.base.subprocess.run", return_value=killed), pytest.raises(verify_claims.SearchFailed):
        search_tracked("/anywhere", "text", ["*.py"])


def test_a_second_run_changes_nothing(repo, monkeypatch):
    """The report written in between repeats every claim, and must not turn them into new ones."""
    first_review = _verify(repo, monkeypatch)
    first = _inventory(repo)
    monkeypatch.setattr("sys.argv", ["generate_report.py"])
    generate_report.main()

    review = _verify(repo, monkeypatch)

    assert _inventory(repo) == first
    assert review["candidates"] == first_review["candidates"]


@pytest.mark.parametrize(
    ("line", "text", "expected"),
    [
        ("        Redis[(Redis<br/>(Cache/Queue))]", "Redis (Cache/Queue)", True),
        ("| **Redis** | cache |", "Redis cache", True),
        ("workers: 40", "workers: 4", False),
        ("celery_workers: 4", "workers: 4", False),
        ("_workers: 4_", "workers: 4", True),
    ],
)
def test_a_claim_is_found_through_markup_but_not_inside_another_word(line, text, expected):
    assert verify_claims.mentions(line, text) is expected


def test_a_broken_claim_that_could_not_be_filed_fails_the_run(repo, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.argv", ["file_issues.py", "--repo", "example/demo"])
    with patch("file_issues.check_duplicate_issue", side_effect=file_issues.DuplicateSearchFailed("offline")):
        assert file_issues.main() == 1


def test_an_inherited_git_dir_does_not_redirect_the_search(repo, monkeypatch):
    """Git hooks export GIT_DIR, and it outranks -C."""
    monkeypatch.setenv("GIT_DIR", str(repo / "absent/.git"))

    found = verify_claims.ClaimsVerifier(str(repo)).verify_claim(_claim(*_CLAIMS[0]))

    assert found.to_dict()["status"] == "wired"


def test_a_search_that_cannot_run_is_not_a_broken_claim(tmp_path):
    verifier = verify_claims.ClaimsVerifier(str(tmp_path / "absent"))

    found = verifier.verify_claim(_claim(*_CLAIMS[0])).to_dict()

    assert found["status"] == "manual"
    assert "The search failed" in found["notes"]

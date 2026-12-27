# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20750: the SLM's signing key is created only where neither side has one, and never replaced."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from autobot_shared import slm_service_key as subject
from autobot_shared.service_signing import sign_request

_NAME = "service:key:slm-backend"
_TTL = 100
_OURS, _OTHER = "a" * 64, "b" * 64
_BASE = "SLM_HOST=sample\n"


class _Redis:
    """The four calls the module makes, with SET NX as the server applies it; bytes, as a raw client answers."""

    def __init__(self, stored: str | None = None, down: bool = False) -> None:
        self.stored, self.down, self.ttl, self.writes = stored, down, None, []
        self.appears: str | None = None  # a key another run writes between our check and our write

    def get(self, name: str):
        assert name == _NAME
        if self.down:
            raise ConnectionRefusedError("down")
        return None if self.stored is None else self.stored.encode()

    def set(self, name: str, value: str, *, nx: bool, ex: int):
        assert (name, nx) == (_NAME, True), "the write itself must be conditional"
        self.writes.append(value)
        if self.appears is not None:
            self.stored = self.appears
        if self.stored is not None:
            return None
        self.stored, self.ttl = value, ex
        return True

    def expire(self, name: str, ttl: int) -> bool:
        assert name == _NAME
        self.ttl = ttl
        return self.stored is not None


def _file(tmp_path: Path, key: str = "", mode: int = 0o640) -> Path:
    path = tmp_path / "slm-secrets.env"
    path.write_text(_BASE + (f"SLM_SERVICE_KEY={key}\n" if key else ""), encoding="utf-8")
    path.chmod(mode)
    return path


def _ensure(path: Path, redis) -> str:
    return subject.ensure_key(path, redis, "slm-backend", _TTL)


def _key_of(path: Path) -> str:
    return subject.parse_env_file(path).get("SLM_SERVICE_KEY", "")


def test_neither_side_has_a_key_so_one_is_created_in_both(tmp_path: Path) -> None:
    path, redis = _file(tmp_path), _Redis()
    assert _ensure(path, redis) == subject.CREATED
    assert len(redis.stored) == 64 and _key_of(path) == redis.stored and redis.ttl == _TTL
    assert path.read_text(encoding="utf-8").startswith(_BASE), "the other settings stay"


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_the_files_rights_and_identity_do_not_change(tmp_path: Path, mode: int) -> None:
    path = _file(tmp_path, mode=mode)
    before = path.stat()
    _ensure(path, _Redis())
    after = path.stat()
    assert stat.S_IMODE(after.st_mode) == mode and after.st_ino == before.st_ino


def test_an_empty_line_and_a_missing_final_newline_still_end_in_one_usable_key(tmp_path: Path) -> None:
    path, redis = _file(tmp_path), _Redis()
    path.write_text("SLM_SERVICE_KEY=\nSLM_HOST=sample", encoding="utf-8")
    assert _ensure(path, redis) == subject.CREATED
    values = subject.parse_env_file(path)
    assert (values["SLM_HOST"], values["SLM_SERVICE_KEY"]) == ("sample", redis.stored)


def test_the_same_key_on_both_sides_is_only_renewed(tmp_path: Path) -> None:
    path, redis = _file(tmp_path, _OURS), _Redis(_OURS)
    assert _ensure(path, redis) == subject.RENEWED
    assert (redis.stored, redis.ttl, redis.writes, _key_of(path)) == (_OURS, _TTL, [], _OURS)


def test_an_expired_redis_copy_gets_the_same_key_back(tmp_path: Path) -> None:
    path, redis = _file(tmp_path, _OURS), _Redis()
    assert _ensure(path, redis) == subject.PUT_BACK
    assert (redis.stored, redis.ttl, _key_of(path)) == (_OURS, _TTL, _OURS)


@pytest.mark.parametrize(
    "own, stored, outcome",
    [("", _OTHER, subject.ONLY_IN_REDIS), (_OURS, _OTHER, subject.DIFFERENT)],
    ids=["only-in-redis", "different"],
)
def test_a_one_sided_or_different_key_is_reported_and_nothing_changes(tmp_path, own, stored, outcome) -> None:
    path, redis = _file(tmp_path, own), _Redis(stored)
    before = path.read_bytes()
    assert _ensure(path, redis) == outcome
    assert path.read_bytes() == before and (redis.stored, redis.ttl, redis.writes) == (stored, None, [])
    assert "FINDING" in subject.REPORTS[outcome]


def test_an_export_line_counts_as_a_key(tmp_path: Path) -> None:
    path = _file(tmp_path)
    path.write_text(f"export SLM_SERVICE_KEY={_OURS}\n", encoding="utf-8")
    assert _ensure(path, _Redis(_OTHER)) == subject.DIFFERENT


def test_a_key_that_appears_between_the_check_and_the_write_is_not_overwritten(tmp_path: Path) -> None:
    """Both sides empty: the file takes what Redis holds. The SLM has its own: the two differ, and it is said."""
    path, redis = _file(tmp_path), _Redis()
    redis.appears = _OTHER
    assert _ensure(path, redis) == subject.CREATED
    assert redis.stored == _OTHER == _key_of(path)

    path, redis = _file(tmp_path, _OURS), _Redis()
    redis.appears = _OTHER
    assert _ensure(path, redis) == subject.DIFFERENT
    assert (redis.stored, _key_of(path)) == (_OTHER, _OURS)


def test_a_file_that_cannot_be_written_leaves_redis_without_a_key(tmp_path: Path, monkeypatch) -> None:
    path, redis = _file(tmp_path), _Redis()

    def full(*_args):
        raise OSError("no space left")

    monkeypatch.setattr(subject, "_write_at", full)
    assert _ensure(path, redis) == subject.FILE_UNREADABLE
    assert redis.writes == [], "a key only Redis holds would never repair itself"


def test_redis_failing_at_the_write_leaves_the_file_as_it_was(tmp_path: Path, monkeypatch) -> None:
    path, redis = _file(tmp_path), _Redis()

    def refuse(*_args, **_options):
        raise RuntimeError("gone")

    monkeypatch.setattr(redis, "set", refuse)
    assert _ensure(path, redis) == subject.REDIS_UNREADABLE
    assert path.read_text(encoding="utf-8") == _BASE


def test_a_confirmed_write_is_kept_without_reading_redis_again(tmp_path: Path, monkeypatch) -> None:
    """Otherwise a read failing right after it left this run's own key in Redis only, for a person to repair."""
    path, redis = _file(tmp_path), _Redis()
    write = redis.set

    def write_then_go_down(*args, **options):
        redis.down = True
        return write(*args, **options)

    monkeypatch.setattr(redis, "set", write_then_go_down)
    assert _ensure(path, redis) == subject.CREATED
    assert _key_of(path) == redis.stored != ""


def test_a_write_whose_answer_was_lost_is_read_back(tmp_path: Path, monkeypatch) -> None:
    path, redis = _file(tmp_path), _Redis()
    write = redis.set

    def write_and_lose_the_answer(*args, **options):
        write(*args, **options)
        raise TimeoutError("no answer")

    monkeypatch.setattr(redis, "set", write_and_lose_the_answer)
    assert _ensure(path, redis) == subject.CREATED
    assert _key_of(path) == redis.stored != ""


@pytest.mark.parametrize("won", ["c" * 20, "c" * 90])
def test_another_writers_key_of_any_length_ends_the_file_cleanly(tmp_path: Path, won: str) -> None:
    path, redis = _file(tmp_path), _Redis()
    redis.appears = won
    assert _ensure(path, redis) == subject.CREATED
    assert path.read_text(encoding="utf-8") == f"{_BASE}SLM_SERVICE_KEY={won}\n"


def test_two_runs_end_with_one_key(tmp_path: Path) -> None:
    path, redis = _file(tmp_path), _Redis()
    assert [_ensure(path, redis), _ensure(path, redis)] == [subject.CREATED, subject.RENEWED]
    assert path.read_text(encoding="utf-8").count("SLM_SERVICE_KEY=") == 1


def test_two_runs_at_the_same_moment_end_with_one_key(tmp_path: Path, monkeypatch) -> None:
    path, redis, start = _file(tmp_path), _Redis(), threading.Barrier(2)
    read = redis.get

    def slow_read(name: str):
        answer = read(name)
        time.sleep(0.05)  # without the file's lock both runs would find nothing here
        return answer

    monkeypatch.setattr(redis, "get", slow_read)

    def run() -> str:
        start.wait(timeout=10)
        return _ensure(path, redis)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [turn.result(timeout=30) for turn in [pool.submit(run), pool.submit(run)]]
    assert sorted(outcomes) == [subject.CREATED, subject.RENEWED]
    assert len(redis.writes) == 1 and _key_of(path) == redis.stored
    assert path.read_text(encoding="utf-8").count("SLM_SERVICE_KEY=") == 1


@pytest.mark.parametrize("won", [None, "c" * 20, "c" * 90], ids=["our-key", "shorter-key", "longer-key"])
def test_a_setting_another_program_adds_meanwhile_stays(tmp_path: Path, monkeypatch, won) -> None:
    path, redis = _file(tmp_path), _Redis()
    redis.appears = won
    write = redis.set

    def write_while_the_file_grows(*args, **options):
        with path.open("a", encoding="utf-8") as other:
            other.write("ADDED_MEANWHILE=yes\n")
        return write(*args, **options)

    monkeypatch.setattr(redis, "set", write_while_the_file_grows)
    assert _ensure(path, redis) == subject.CREATED
    values = subject.parse_env_file(path)
    assert (values["SLM_HOST"], values["ADDED_MEANWHILE"]) == ("sample", "yes")
    assert values["SLM_SERVICE_KEY"] == redis.stored != ""


def test_a_setting_added_before_redis_fails_stays_too(tmp_path: Path, monkeypatch) -> None:
    path, redis = _file(tmp_path), _Redis()

    def refuse_while_the_file_grows(*_args, **_options):
        with path.open("a", encoding="utf-8") as other:
            other.write("ADDED_MEANWHILE=yes\n")
        raise RuntimeError("gone")

    monkeypatch.setattr(redis, "set", refuse_while_the_file_grows)
    assert _ensure(path, redis) == subject.REDIS_UNREADABLE
    assert subject.parse_env_file(path) == {"SLM_HOST": "sample", "ADDED_MEANWHILE": "yes"}


def test_a_side_that_cannot_be_read_creates_nothing(tmp_path: Path, monkeypatch) -> None:
    path, redis = _file(tmp_path), _Redis()
    assert _ensure(path, None) == subject.REDIS_UNREADABLE
    assert _ensure(tmp_path / "absent.env", redis) == subject.FILE_UNREADABLE
    path.write_bytes(b"\xff\xfe")
    assert _ensure(path, redis) == subject.FILE_UNREADABLE
    assert redis.writes == [] and path.read_bytes() == b"\xff\xfe"

    from autobot_shared import redis_client

    path, down = _file(tmp_path), _Redis(down=True)

    def refuse(**_kwargs):
        raise RuntimeError("the client could not be built")

    monkeypatch.setattr(redis_client, "get_redis_client", refuse)
    assert subject.ensure_from_file(path) == subject.REDIS_UNREADABLE
    monkeypatch.setattr(redis_client, "get_redis_client", lambda **_k: down)
    assert subject.ensure_from_file(path) == subject.REDIS_UNREADABLE
    assert down.writes == [] and path.read_text(encoding="utf-8") == _BASE


def test_a_file_every_user_can_read_gets_no_key(tmp_path: Path) -> None:
    path, redis = _file(tmp_path, mode=0o644), _Redis()
    assert _ensure(path, redis) == subject.FILE_NOT_PRIVATE
    assert redis.writes == [] and path.read_text(encoding="utf-8") == _BASE


def test_the_ensure_command_prints_an_outcome_and_never_the_key(tmp_path: Path, monkeypatch, capsys) -> None:
    from autobot_shared import redis_client

    path, redis = _file(tmp_path), _Redis()
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(redis_client, "get_redis_client", lambda **_k: redis)
    assert subject.main(["--secrets-file", str(path), "ensure"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["outcome"] == subject.CREATED
    assert redis.stored and redis.stored not in captured.out + captured.err


def test_every_outcome_has_a_report_that_names_the_issue_when_it_is_a_finding() -> None:
    fine = {subject.CREATED, subject.PUT_BACK, subject.RENEWED}
    assert {name for name, text in subject.REPORTS.items() if "FINDING #20750" not in text} == fine


# --- signing ---------------------------------------------------------------------


@pytest.fixture
def _no_key(monkeypatch):
    for name in ("SLM_SERVICE_KEY", "SLM_SECRETS_FILE", "SLM_SERVICE_ID"):
        monkeypatch.delenv(name, raising=False)


def test_without_a_key_signing_refuses(_no_key) -> None:
    with pytest.raises(subject.SigningKeyMissing):
        subject.signed_headers("POST", "/api/internal/x")


def test_a_key_created_while_the_slm_runs_is_found_in_its_secrets_file(_no_key, tmp_path: Path, monkeypatch) -> None:
    path = _file(tmp_path)
    monkeypatch.setenv("SLM_SECRETS_FILE", str(path))
    assert subject.service_key() == ""
    redis = _Redis()
    _ensure(path, redis)
    headers = subject.signed_headers("post", "/api/internal/x")
    expected = sign_request("slm-backend", redis.stored, "POST", "/api/internal/x", int(headers["X-Service-Timestamp"]))
    assert headers == expected


def test_the_sign_command_takes_the_key_of_an_export_line(_no_key, tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(os, "environ", dict(os.environ))
    path = _file(tmp_path)
    path.write_text(f"export SLM_SERVICE_KEY={_OURS}\n", encoding="utf-8")
    assert subject.main(["--secrets-file", str(path), "sign", "POST", "/p"]) == 0
    headers = json.loads(capsys.readouterr().out)
    assert headers == sign_request("slm-backend", _OURS, "POST", "/p", int(headers["X-Service-Timestamp"]))


def test_the_sign_command_prints_headers_or_fails_with_nothing_on_stdout(_no_key, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(os, "environ", dict(os.environ))
    assert subject.main(["--secrets-file", str(_file(tmp_path)), "sign", "POST", "/p"]) == 1
    assert capsys.readouterr().out == ""
    assert subject.main(["--secrets-file", str(_file(tmp_path, _OURS)), "sign", "POST", "/p"]) == 0
    out = capsys.readouterr().out
    assert set(json.loads(out)) == {"X-Service-ID", "X-Service-Signature", "X-Service-Timestamp"} and _OURS not in out

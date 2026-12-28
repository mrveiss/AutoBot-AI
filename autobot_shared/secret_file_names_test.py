# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Secret-shaped file names, and the near misses that are not (#19339)."""

import pytest

from autobot_shared import secret_redaction_vocabulary as vocabulary
from autobot_shared.secret_file_names import _MAX_COPY_MARKS, is_secret_file_name


@pytest.mark.parametrize(
    "name",
    [
        "credentials.json", "secrets.toml", "api-token.txt", "db_password.conf", "my.private.key.txt",
        "server.pem", "tls.key", "id_rsa", "id_ed25519.pub", ".env", ".env.local", "prod.env",
        ".env-production", ".env_local", ".envrc",
        ".netrc", "API_KEY.yaml", "apikeys.json", "service-account-key.json", "key.json", "keys.json",
        "ssh_key", "gcp.service_account.key.json", "credentials2.json",
    ],
)  # fmt: skip
def test_a_secret_shaped_name_is_matched(name: str) -> None:
    assert is_secret_file_name(name)


@pytest.mark.parametrize(
    "name",
    ["tokenizer.py", "secretary.md", "README.md", "app.conf", "keyboard.md", "guide.md", "key-concepts.md", "key.md"],
)
def test_an_ordinary_name_is_not(name: str) -> None:
    assert not is_secret_file_name(name)


_OLD_WORDS = [
    "secret", "secrets", "credential", "credentials", "token", "tokens", "password", "passwords", "passwd",
    "apikey", "apikeys", "privatekey",
]  # fmt: skip


@pytest.mark.parametrize("word", _OLD_WORDS)
@pytest.mark.parametrize("shape", ["{w}.txt", "x_{w}.txt", "{w}_x.txt", "{W}.TXT", "x-{W}.md"])
def test_every_word_of_the_old_list_still_marks_a_file(word: str, shape: str) -> None:
    assert is_secret_file_name(shape.format(w=word, W=word.upper()))


@pytest.mark.parametrize(
    "name",
    ["private_key", "api_key", "pass_word.txt", "pass-words.md", "pass_wd.txt", "pass word.txt", "PASS_WORD.TXT", "db.pass_word.conf"],
)  # fmt: skip
def test_a_split_or_joined_compound_still_marks_a_file(name: str) -> None:
    assert is_secret_file_name(name)


@pytest.mark.parametrize("name", ["pass_through.py", "seed_data.sql", "salt_states.sls", "cert_manager.md"])
def test_an_ambiguous_noun_alone_does_not_mark_a_file(name: str) -> None:
    assert not is_secret_file_name(name)


@pytest.mark.parametrize(
    "name", ["prod.env.json", "staging.env.yaml", "app.env.txt", "key.conf", "key.cfg", "keys.cfg"]
)
def test_an_env_file_with_a_data_suffix_and_a_bare_key_config_are_secret(name: str) -> None:
    """``*.env.*`` and the config suffixes the default ingest set now reaches (#19339 review)."""
    assert is_secret_file_name(name)


@pytest.mark.parametrize("name", ["environment.md", "envelope.json", "keyboard.conf", "monkey.cfg"])
def test_names_that_only_contain_env_or_key_are_not(name: str) -> None:
    assert not is_secret_file_name(name)


@pytest.mark.parametrize(
    "name", [".npmrc", ".pypirc", "shadow", "gshadow", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker"]
)
def test_credential_stores_are_matched_19974(name):
    assert is_secret_file_name(name)


@pytest.mark.parametrize("name", ["shadow.css", "shadows.py", "docker-compose.yml", "kube.md", "ssh.md"])
def test_names_near_a_credential_store_are_not_19974(name):
    assert not is_secret_file_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "server.der", "AuthKey_ABC123.p8", "platform.pk8", "deploy.ppk", "codesign.pvk", "signing.snk",
        "hadoop.jceks", "client.bks", "service.keytab", "vault.kdb", "SERVER.P8",
    ],
)  # fmt: skip
def test_private_keys_and_keystores_in_other_formats_are_matched_23641(name):
    assert is_secret_file_name(name)


@pytest.mark.parametrize("name", ["server.crt", "ca.cer", "order.txt", "folder.md", "keytab.md"])
def test_public_certificates_and_names_near_a_key_format_are_not_23641(name):
    """Public certificates are not secrets (#23641), and a name merely ending in ``der`` is not a key."""
    assert not is_secret_file_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "server.pem.bak", "tls.pem.old", "keystore.p12.bak", "server.pem.expired", "SERVER.PEM.BAK",
        "server.key~", "server.pem.~1~", "server.pem.2026-12-23", "server.pem-20261223",
        "key.pem.1234.2026-12-23@10:11:12~", ".env~", ".env_backup", "prod.env~", ".netrc.bak", ".kube.old",
        "shadow.save", "shadow-", "gshadow-", "key.json.bak", "credentials2.json.tmp", ".netrc.gz", "shadow.bak.gz",
        "#server.pem#", "#.env#", ".id_rsa.swp", ".netrc.swo", ".env.swp",
        "#.my.cnf.1#", "#.netrc-20261223#", "#.netrc#.1#", "##.my.cnf.1##",
    ],
)  # fmt: skip
def test_a_copy_of_a_secret_is_a_secret_23641(name):
    """A backup, compressed copy or editor's working file holds what its original held (#23641)."""
    assert is_secret_file_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "notes.txt.bak", "README.md~", "app.log.1", "server.crt.bak", "ca.cer.old", "key.md.orig", "shadow.css.bak",
        "python3.11", "~", "logs.tar.gz", "#notes.md#", ".notes.md.swp", ".bashrc", "#notes.md.1#",
    ],
)  # fmt: skip
def test_a_copy_of_an_ordinary_file_is_not_a_secret_23641(name):
    assert not is_secret_file_name(name)


def test_the_copy_marks_taken_off_one_name_are_bounded_23641():
    """A real copy carries a few marks; past the bound a name fails closed, and a run of ``~`` is one mark."""
    assert is_secret_file_name(".netrc" + ".bak" * _MAX_COPY_MARKS)
    assert is_secret_file_name(".netrc" + ".bak" * (_MAX_COPY_MARKS + 1))
    assert is_secret_file_name(".netrc" + "~" * (_MAX_COPY_MARKS + 1))
    assert is_secret_file_name(".env" + "~" * (_MAX_COPY_MARKS + 1))
    assert not is_secret_file_name("a" + "~" * 10_000)
    assert is_secret_file_name("notes.txt" + ".bak" * (_MAX_COPY_MARKS + 1))
    assert is_secret_file_name("notes" + ".1.bak" * _MAX_COPY_MARKS)


@pytest.mark.parametrize(
    "name", ["1.3.6.1.4.1.311.21.8.1", "10.4.2.1.0.0.0.0.0.0.0.5", "app-1_2.3.4.5.6.7.8.9.10.11", "notes.txt.1.2.3"]
)
def test_the_parts_of_one_number_are_one_copy_mark_23674(name: str) -> None:
    assert not is_secret_file_name(name)


@pytest.mark.parametrize("original", [".netrc", "server.pem", "server.key", "id_rsa", "shadow", "api-token.txt"])
@pytest.mark.parametrize("stamp", ["-2026-12-23", ".1.2.3.4.5.6.7.8.9.10.11", ".2026.12.23.10.11.12.1.2.3.bak~"])
def test_a_stamped_copy_of_a_secret_stays_secret_23674(original: str, stamp: str) -> None:
    assert is_secret_file_name(original + stamp)


@pytest.mark.parametrize(
    "name",
    [
        "server.pem.2026-12-23.expired",
        ".env.2026-12-23.local",
        "server.pem.1-2.enc",
        "id.p12.2026_12_23.prod",
    ],
)
def test_a_stamp_run_before_a_suffix_keeps_a_secret_secret_23674(name: str) -> None:
    assert is_secret_file_name(name)


def test_a_dash_after_a_key_extension_is_not_turned_into_a_dot_23674() -> None:
    assert not is_secret_file_name("server.pem-12.1.txt")


_CLIENT_CONFIGS = [".my.cnf", ".s3cfg", ".boto", ".dockercfg", ".terraformrc"]


@pytest.mark.parametrize("name", _CLIENT_CONFIGS)
@pytest.mark.parametrize("shape", ["{n}", "{N}", "{n}.bak", "{n}~", "#{n}#"])
def test_client_configs_with_credentials_and_their_copies_are_secret_23674(name: str, shape: str) -> None:
    assert is_secret_file_name(shape.format(n=name, N=name.upper()))


@pytest.mark.parametrize("name", ["my.cnf.md", "s3cfg.md", "boto.py", "dockercfg.md"])
def test_names_near_a_client_config_are_not_23674(name: str) -> None:
    assert not is_secret_file_name(name)


def test_a_100k_word_stem_is_judged_in_linear_time_23675(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each look at the vocabulary takes a few words, never the whole prefix, so the work grows with the stem."""
    judged = 0
    real_match = vocabulary.matches_vocabulary

    def bounded_match(name, policy):
        nonlocal judged
        judged += len(name)
        assert len(name) <= 16, "the whole prefix was judged"
        return real_match(name, policy)

    monkeypatch.setattr(vocabulary, "matches_vocabulary", bounded_match)
    stem = "a." * 100_000
    assert not vocabulary.is_credential_file_stem(stem)
    assert 0 < judged <= 4 * len(stem)
    assert vocabulary.is_credential_file_stem(stem + "api.token")
    assert vocabulary.is_credential_file_stem(stem + "pass.word")
    assert not is_secret_file_name(stem + "md")
    assert vocabulary.is_credential_file_stem("ssh_ke_y")  # a split ``key`` still counts the word beside it


def test_a_long_run_of_number_stamps_is_judged_23675() -> None:
    """The copy mark for a stamp is bounded, so a name of stamps that never reaches its end stays cheap."""
    assert not is_secret_file_name("a" + "-1" * 100_000 + ".md")
    assert not is_secret_file_name("a" + "-1x" * 100_000 + ".md")  # stamps that do not collapse into one run


@pytest.mark.parametrize(
    "name",
    [
        "app.secret", "db.passwd", "admin.password", "git.credentials", "api.token", ".token", "API.TOKEN",
        "prod.htpasswd", "deploy.netrc", "authorized_keys", "known_hosts", "my_id_rsa", "deploy-id_ed25519",
        "host.id_ecdsa", "old_id_dsa", "ssh_known_hosts", "git-authorized_keys", "known_hosts.old", "api.token.bak",
    ],
)  # fmt: skip
def test_the_names_the_node_command_check_refused_are_secret_23659(name: str) -> None:
    assert is_secret_file_name(name)


@pytest.mark.parametrize("name", ["valid_rsa", "invalid_dsa.py", "tokenizer.token_ids", "known_hosts.md"])
def test_names_near_the_node_command_entries_are_not_23659(name: str) -> None:
    assert not is_secret_file_name(name)

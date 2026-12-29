# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A type a plugin adds is read; a disabled, broken or doubly declared one is refused with why (#23845)."""

import asyncio

import pytest

import file_type_entries
from api.knowledge import _extract_file_content, require_safe_kb_name
from autobot_shared.file_types_contract import FileType
from autobot_shared.plugin_attribution import registering_for_plugin, reverse_recorded
from autobot_shared.plugin_sdk.connection_points import PointDeclaration
from autobot_shared.ssot_config import config
from file_type_claims import KNOWN_FILE_TYPES
from file_type_registry import FileTypeRegistry, FileTypeUnavailable, file_types
from knowledge.upload_rejections import UploadRejection
from media.document.extraction import (
    DocumentDependencyError,
    DocumentExtractionError,
    ExtractedDocument,
    extract_document,
)
from utils.document_extractors import DocumentExtractor
from utils.document_parser import DocumentParser


def _type(name: str = "demo", extension: str = ".demo", **changes) -> FileType:
    fields = {
        "name": name,
        "extensions": (extension,),
        "media_types": (f"application/x-{name}",),
        "category": "document",
        "read": lambda raw, filename: ExtractedDocument(format=name, text=f"read {len(raw)} bytes"),
        "upload_extensions": (extension,),
    }
    return FileType(**{**fields, **changes})


@pytest.fixture
def plugin_type(monkeypatch):
    """``.demo`` added as a plugin would add it, from ``initialize()``; removed afterwards."""
    monkeypatch.setattr(file_types, "_entries", list(file_types._load()))
    monkeypatch.setattr(file_type_entries, "is_package_running", lambda name: True)
    with registering_for_plugin("demo-plugin"):
        file_types.register(_type())
    yield
    reverse_recorded("demo-plugin")


@pytest.mark.asyncio
async def test_a_plugin_adds_a_type_without_a_change_in_the_base(plugin_type, tmp_path) -> None:
    path = tmp_path / "a.demo"
    await asyncio.to_thread(path.write_bytes, b"four")

    require_safe_kb_name("a.demo")
    assert _extract_file_content("a.demo", b"four") == ("read 4 bytes", None)
    assert await DocumentExtractor.extract_from_file(path) == "read 4 bytes"
    assert extract_document(b"four", "application/x-demo").text == "read 4 bytes"


def test_the_type_goes_when_the_plugin_is_removed(plugin_type) -> None:
    reverse_recorded("demo-plugin")

    assert ".demo" not in file_types.upload_extensions()
    with pytest.raises(FileTypeUnavailable, match="was removed"):
        file_types.require(".demo")
    with pytest.raises(FileTypeUnavailable, match="read only by the API server"):
        file_types.require(".never")


def test_a_removed_type_is_never_read_as_text_and_can_come_back(plugin_type) -> None:
    reverse_recorded("demo-plugin")

    assert file_types.blocks_text_read(".demo")
    with pytest.raises(DocumentDependencyError, match="was removed"):
        extract_document(b"four", "application/x-demo")
    with registering_for_plugin("demo-plugin"):
        file_types.register(_type())
    assert file_types.require(".demo").name == "demo"


def test_a_plugin_that_is_not_enabled_is_refused(plugin_type, monkeypatch) -> None:
    monkeypatch.setattr(file_type_entries, "is_package_running", lambda name: False)

    with pytest.raises(UploadRejection, match="not enabled"):
        require_safe_kb_name("a.demo")


def test_a_disabled_type_is_refused_at_upload_with_the_reason(monkeypatch) -> None:
    monkeypatch.setattr(config.misc, "disabled_file_types", "docx")

    with pytest.raises(UploadRejection) as caught:
        require_safe_kb_name("a.docx")

    assert "docx file type is disabled by the administrator" in caught.value.detail
    assert ".docx" not in caught.value.detail_params["allowed"]
    with pytest.raises(UploadRejection, match="disabled"):
        _extract_file_content("a.docx", b"PK")


@pytest.mark.parametrize("name,raw,mime", [("pdf", b"%PDF-1.4", ""), ("json", b"{}", "application/json")])
def test_a_disabled_type_is_never_read_as_text(monkeypatch, name, raw, mime) -> None:
    monkeypatch.setattr(config.misc, "disabled_file_types", name)

    with pytest.raises(DocumentDependencyError, match="disabled"):
        extract_document(raw, mime)


def test_a_disabled_type_is_not_read_by_a_related_ones_parser(monkeypatch, tmp_path) -> None:
    """A presentation called ``.odg``: both are read the same way, and the content says ``.odp``."""
    monkeypatch.setattr(config.misc, "disabled_file_types", "odp")
    path = tmp_path / "slides.odg"
    path.write_bytes(b"x")

    text, metadata = DocumentParser()._extract_text_sync(path, [".odp", ".odg"])

    assert text == "" and "odp file type is disabled" in metadata["extraction_error"]


def test_an_unknown_disabled_name_is_reported(monkeypatch) -> None:
    monkeypatch.setattr(config.misc, "disabled_file_types", "docks")

    assert "no file type" in file_types.refusals()["docks"]


def test_a_second_claim_on_an_extension_is_refused(plugin_type) -> None:
    with pytest.raises(ValueError, match="already declared"):
        file_types.register(_type("other", ".demo"))


def test_an_extension_the_filename_policy_refuses_cannot_be_added() -> None:
    with pytest.raises(ValueError, match="filename policy"):
        file_types.register(_type("program", ".exe"))


class _Packages:
    def __init__(self, *declared) -> None:
        self._declared = list(declared)

    def declarations(self, point):
        return self._declared


def _declared(package: str, holds: dict, value=None, why=None):
    return PointDeclaration(package, f"{package}:FILE_TYPES", holds, why), value


def _registry(*declared, known=None) -> FileTypeRegistry:
    return FileTypeRegistry(_Packages(*declared), known=known or {})


def test_the_known_claims_are_what_the_built_in_packages_declare() -> None:
    declared = {t.name: (set(t.extensions), set(t.media_types)) for t in file_types.types()}

    assert declared == {name: (set(e), set(m)) for name, (e, m) in KNOWN_FILE_TYPES.items()}


def test_one_broken_declaration_does_not_take_the_others_down() -> None:
    value = (_type("good", ".good"), _type("bad", ".bad", category="nothing"))
    holds = {"good": [".good"], "bad": [".bad"], "absent": [".absent"]}
    registry = _registry(_declared("one", holds, value))

    assert registry.require(".good").name == "good"
    for extension, why in ((".bad", "unknown category"), (".absent", "does not provide it")):
        with pytest.raises(FileTypeUnavailable, match=why):
            registry.require(extension)


@pytest.mark.parametrize("changes", [{"name": ["bad"]}, {"category": ["document"]}, {"upload_extensions": ([],)}])
def test_a_declaration_with_a_list_for_a_name_does_not_close_the_others(changes) -> None:
    value = (_type("good", ".good"), _type(**{"name": "bad", "extension": ".bad", **changes}))
    registry = _registry(_declared("one", {"good": [".good"], "bad": [".bad"]}, value))

    assert registry.require(".good").name == "good"
    with pytest.raises(FileTypeUnavailable):
        registry.require(".bad")


@pytest.mark.parametrize("media_types", [(), None, ("Not/Lower",), ("noslash",), "a/b"])
def test_media_types_have_to_be_a_tuple_of_type_and_subtype(media_types) -> None:
    registry = _registry(_declared("one", {"m": [".m"]}, (_type("m", ".m", media_types=media_types),)))

    with pytest.raises(FileTypeUnavailable, match="media types"):
        registry.require(".m")
    assert registry.document_media_types() == {".m": ""}


def test_a_package_that_does_not_load_is_refused_with_that_reason_by_media_type_too() -> None:
    why = "its package one could not be loaded"
    registry = _registry(_declared("one", {"doc": [".doc"]}, why=why), known=KNOWN_FILE_TYPES)

    with pytest.raises(FileTypeUnavailable, match="could not be loaded"):
        registry.for_content("text", "", "application/msword")
    assert registry.blocks_text_read(".doc")


@pytest.mark.parametrize("name", sorted(KNOWN_FILE_TYPES))
def test_a_lost_declaration_leaves_the_type_claimed_and_refused(name) -> None:
    registry = _registry(known=KNOWN_FILE_TYPES)
    extensions, media_types = KNOWN_FILE_TYPES[name]

    for extension in extensions:
        assert registry.blocks_text_read(extension)
        assert "no installed package" in registry.unavailable_reason(extension)
    for media_type in media_types:
        assert "no installed package" in registry.unavailable_reason(media_type=media_type)


def test_a_refused_declaration_does_not_close_a_usable_type() -> None:
    registry = _registry(
        _declared("good", {"a": [".same"]}, (_type("a", ".same"),)),
        _declared("bad", {"b": [".same", ".other"]}, why="its package bad could not be loaded"),
    )

    assert registry.require(".same").name == "a"
    with pytest.raises(FileTypeUnavailable, match="could not be loaded"):
        registry.require(".other")


def test_two_packages_declaring_one_extension_close_it_for_both() -> None:
    registry = _registry(
        _declared("one", {"a": [".same"]}, (_type("a", ".same"),)),
        _declared("two", {"b": [".same"]}, (_type("b", ".same"),)),
    )

    for name in ("a", "b"):
        with pytest.raises(FileTypeUnavailable, match="two packages declare .same"):
            registry.require_named(name)


@pytest.mark.parametrize("name", ["text", "json", "html"])
def test_unnamed_bytes_are_refused_when_text_is_disabled(monkeypatch, name) -> None:
    monkeypatch.setattr(config.misc, "disabled_file_types", name)
    extension = {"text": ".txt", "json": ".json", "html": ".html"}[name]

    with pytest.raises(DocumentDependencyError, match="disabled"):
        extract_document(b"body", "application/octet-stream", f"a{extension}")
    if name == "text":
        with pytest.raises(DocumentDependencyError, match="disabled"):
            extract_document(b"body")


def test_a_legacy_office_file_with_no_name_is_refused() -> None:
    with pytest.raises(DocumentExtractionError, match="legacy Office"):
        extract_document(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 binary")

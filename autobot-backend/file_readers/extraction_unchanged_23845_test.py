# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Extraction output of the existing file types is what it was before the registry (#23845).

The expected values were taken from the code before the change, over these fixtures. The spreadsheet,
presentation and OpenDocument libraries are replaced by stand-ins, so the values do not depend on their versions.
"""

import io
import sys
import types
import zipfile
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.knowledge import _extract_file_content
from media.document.extraction import DocumentExtractionError, extract_document
from utils.document_extractors import DocumentExtractor
from utils.document_parser import parse_document_text


def docx_bytes():
    from docx import Document

    doc = Document()
    doc.add_paragraph("First paragraph")
    doc.add_paragraph("")
    doc.add_paragraph("Second paragraph")
    table = doc.add_table(rows=2, cols=2)
    for r, row in enumerate(table.rows):
        for c, cell in enumerate(row.cells):
            cell.text = f"r{r}c{c}"
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _zip(member, content, first=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        if first:
            archive.writestr("mimetype", first)
        archive.writestr(member, content)
    return out.getvalue()


def _odf(kind):
    return _zip("content.xml", "<x/>", first=f"application/vnd.oasis.opendocument.{kind}")


class _Node:
    def __init__(self, kind, children=(), data=None, name=None):
        self.kind, self.childNodes, self.name = kind, list(children), name
        if data is not None:
            self.data = data

    def getElementsByType(self, kind):
        found = []
        for child in self.childNodes:
            if child.kind == kind:
                found.append(child)
            found += child.getElementsByType(kind)
        return found

    def getAttribute(self, _name):
        return self.name


def _paragraph(line):
    return _Node("P", [_Node("t", data=line)])


def _odf_document(_path):
    row = _Node("Row", [_Node("Cell", [_paragraph("a")]), _Node("Cell", [_paragraph("b")])])
    page = _Node("Page", [_paragraph("On a page")])
    return _Node("doc", [_paragraph("Odf one"), _Node("Table", [row], name="Sheet1"), page])


def _workbook(_path, data_only=False):
    sheet = SimpleNamespace(iter_rows=lambda values_only: [("name", "count"), (None, None), ("apples", 3)])
    book = {"Data": sheet}
    return _Book(book)


class _Book(dict):
    @property
    def sheetnames(self):
        return list(self)


def _presentation(_path):
    shapes = [SimpleNamespace(text="Title line"), SimpleNamespace(text="  "), SimpleNamespace(text="Body line")]
    notes = SimpleNamespace(notes_text_frame=SimpleNamespace(text="a note"))
    return SimpleNamespace(slides=[SimpleNamespace(shapes=shapes, has_notes_slide=True, notes_slide=notes)])


def _module(name, **members):
    module = types.ModuleType(name)
    module.__spec__ = ModuleSpec(name, None)
    module.__dict__.update(members)
    return module


OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"legacy binary body"


def office_modules():
    """Stand-ins for openpyxl, python-pptx and odfpy, so the output does not depend on what is installed."""
    text = _module("odf.text", P="P")
    opendocument = _module("odf.opendocument", load=_odf_document)
    table = _module("odf.table", Table="Table", TableCell="Cell", TableRow="Row")
    draw = _module("odf.draw", Page="Page")
    odf = _module("odf", text=text, opendocument=opendocument, table=table, draw=draw)
    return {
        "textract": _module("textract", process=lambda _path: b"legacy document text"),
        "openpyxl": _module("openpyxl", load_workbook=_workbook),
        "pptx": _module("pptx", Presentation=_presentation),
        "odf": odf,
        "odf.text": text,
        "odf.opendocument": opendocument,
        "odf.table": table,
        "odf.draw": draw,
    }


def pdf_bytes():
    stream = b"BT /F1 12 Tf 72 700 Td (Hello from a pdf page with enough words to count as a text layer here) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(str(number).encode() + b" 0 obj\n" + body + b"\nendobj\n")
    start = out.tell()
    out.write(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(start).encode() + b"\n%%EOF\n")
    return out.getvalue()


FIXTURES = {
    "a.pdf": pdf_bytes,
    "a.doc": lambda: OLE2,
    "a.ppt": lambda: OLE2,
    "a.docx": docx_bytes,
    "a.xlsx": lambda: _zip("xl/workbook.xml", "<x/>"),
    "a.pptx": lambda: _zip("ppt/presentation.xml", "<x/>"),
    "a.odt": lambda: _odf("text"),
    "a.ods": lambda: _odf("spreadsheet"),
    "a.odp": lambda: _odf("presentation"),
    "a.odg": lambda: _odf("graphics"),
    "a.txt": lambda: b"plain line\nsecond",
    "a.md": lambda: b"# Head\n\nbody",
    "a.csv": lambda: b"a,b\n1,2",
    "a.json": lambda: b'{"k": [1, 2]}',
    "a.html": lambda: b"<html><head><title>T</title></head><body><p>Para</p><script>x()</script></body></html>",
}


EXPECTED = {
    "a.doc": {
        "extractor": "legacy document text",
        "parser": ["legacy document text", {"extraction_success": True, "format": ".doc", "text_length": 20}],
    },
    "a.ppt": {
        "extractor": "--- Slide 1 ---\nTitle line\nBody line\n[Speaker Notes: a note]",
        "parser": [
            "--- Slide 1 ---\nTitle line\nBody line\n[Speaker Notes: a note]",
            {"extraction_success": True, "format": ".ppt", "slide_count": 1, "text_length": 60},
        ],
    },
    "a.csv": {
        "extractor": "a,b\n1,2",
        "media": ["text", "a,b\n1,2", 0, None],
        "upload": ["a,b\n1,2", False],
    },
    "a.docx": {
        "extractor": "First paragraph\n\nSecond paragraph\n\n--- Tables ---\n\nr0c0 | r0c1\nr1c0 | r1c1",
        "media": ["docx", "First paragraph\nSecond paragraph", 1, None],
        "upload": ["First paragraph\nSecond paragraph\n\n--- Tables ---\nr0c0 | r0c1\nr1c0 | r1c1", True],
        "parser": [
            "First paragraph\nSecond paragraph\n\n--- Tables ---\nr0c0 | r0c1\nr1c0 | r1c1",
            {"extraction_success": True, "format": ".docx", "paragraph_count": 2, "table_count": 1, "text_length": 72},
        ],
    },
    "a.html": {
        "extractor": "Para",
        "media": [
            "text",
            "<html><head><title>T</title></head><body><p>Para</p><script>x()</script></body></html>",
            0,
            None,
        ],
        "upload": ["Para", False],
    },
    "a.json": {
        "extractor": '{\n  "k": [\n    1,\n    2\n  ]\n}',
        "media": ["text", '{"k": [1, 2]}', 0, None],
        "upload": ['{\n  "k": [\n    1,\n    2\n  ]\n}', False],
    },
    "a.md": {
        "extractor": "# Head\n\nbody",
        "media": ["text", "# Head\n\nbody", 0, None],
        "upload": ["# Head\n\nbody", False],
    },
    "a.odg": {
        "extractor": "--- Page 1 ---\nOn a page",
        "media": ["odg", "--- Page 1 ---\nOn a page", 0, None],
        "parser": [
            "--- Page 1 ---\nOn a page",
            {"extraction_success": True, "format": ".odg", "page_count": 1, "text_length": 24},
        ],
    },
    "a.odp": {
        "extractor": "--- Page 1 ---\nOn a page",
        "media": ["odp", "--- Page 1 ---\nOn a page", 0, None],
        "upload": ["--- Page 1 ---\nOn a page", False],
        "parser": [
            "--- Page 1 ---\nOn a page",
            {"extraction_success": True, "format": ".odp", "page_count": 1, "text_length": 24},
        ],
    },
    "a.ods": {
        "extractor": "--- Table: Sheet1 ---\na | b",
        "media": ["ods", "--- Table: Sheet1 ---\na | b", 0, None],
        "upload": ["--- Table: Sheet1 ---\na | b", False],
        "parser": [
            "--- Table: Sheet1 ---\na | b",
            {"extraction_success": True, "format": ".ods", "table_count": 1, "text_length": 27},
        ],
    },
    "a.odt": {
        "extractor": "Odf one\na\nb\nOn a page",
        "media": ["odt", "Odf one\na\nb\nOn a page", 0, None],
        "upload": ["Odf one\na\nb\nOn a page", False],
        "parser": [
            "Odf one\na\nb\nOn a page",
            {"extraction_success": True, "format": ".odt", "paragraph_count": 4, "text_length": 21},
        ],
    },
    "a.pdf": {
        "extractor": "## Page 1\nHello from a pdf page with enough words to count as a text layer here",
        "media": ["pdf", "## Page 1\nHello from a pdf page with enough words to count as a text layer here", 0, 1],
        "upload": ["Hello from a pdf page with enough words to count as a text layer here", True],
        "parser": [
            "## Page 1\nHello from a pdf page with enough words to count as a text layer here",
            {"extraction_success": True, "format": ".pdf", "page_count": 1, "table_count": 0, "text_length": 79},
        ],
    },
    "a.pptx": {
        "extractor": "--- Slide 1 ---\nTitle line\nBody line\n[Speaker Notes: a note]",
        "media": ["pptx", "--- Slide 1 ---\nTitle line\nBody line\n[Speaker Notes: a note]", 0, None],
        "upload": ["--- Slide 1 ---\nTitle line\nBody line\n[Speaker Notes: a note]", False],
        "parser": [
            "--- Slide 1 ---\nTitle line\nBody line\n[Speaker Notes: a note]",
            {"extraction_success": True, "format": ".pptx", "slide_count": 1, "text_length": 60},
        ],
    },
    "a.txt": {
        "extractor": "plain line\nsecond",
        "media": ["text", "plain line\nsecond", 0, None],
        "upload": ["plain line\nsecond", False],
    },
    "a.xlsx": {
        "extractor": "--- Sheet: Data ---\nname | count\napples | 3",
        "media": ["xlsx", "--- Sheet: Data ---\nname | count\napples | 3", 0, None],
        "upload": ["--- Sheet: Data ---\nname | count\napples | 3", False],
        "parser": [
            "--- Sheet: Data ---\nname | count\napples | 3",
            {"extraction_success": True, "format": ".xlsx", "sheet_count": 1, "text_length": 43},
        ],
    },
}


@pytest.fixture(autouse=True)
def office_libraries(monkeypatch):
    for name, module in office_modules().items():
        monkeypatch.setitem(sys.modules, name, module)


def _written(name: str, tmp_path) -> Path:
    path = tmp_path / name
    path.write_bytes(FIXTURES[name]())
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(EXPECTED))
async def test_the_document_extractor_reads_it_as_before(name, tmp_path) -> None:
    assert await DocumentExtractor.extract_from_file(_written(name, tmp_path)) == EXPECTED[name]["extractor"]


@pytest.mark.parametrize("name", sorted(n for n in EXPECTED if "media" in EXPECTED[n]))
def test_the_media_pipeline_reads_it_as_before(name) -> None:
    got = extract_document(FIXTURES[name]())
    assert [got.format, got.text, len(got.tables), got.page_count] == EXPECTED[name]["media"]


@pytest.mark.parametrize("name", sorted(n for n in EXPECTED if "upload" in EXPECTED[n]))
def test_an_upload_reads_it_as_before(name) -> None:
    text, extracted = _extract_file_content(name, FIXTURES[name]())
    assert [text, extracted is not None] == EXPECTED[name]["upload"]


@pytest.mark.parametrize("name", sorted(n for n in EXPECTED if "parser" in EXPECTED[n]))
def test_the_document_parser_reads_it_as_before(name, tmp_path) -> None:
    text, metadata = parse_document_text(_written(name, tmp_path))
    counts = {key: value for key, value in metadata.items() if key not in ("file_name", "file_size")}
    assert [text, counts] == EXPECTED[name]["parser"]


def test_the_media_pipeline_no_longer_decodes_a_legacy_file_as_text() -> None:
    """Before #23845 these bytes came back as text; now the type's reader takes them, or they are refused."""
    assert extract_document(OLE2, filename="a.doc").text == "legacy document text"
    assert extract_document(OLE2, "application/msword").text == "legacy document text"
    for arguments in ({"filename": "a.ppt"}, {}):
        with pytest.raises(DocumentExtractionError):
            extract_document(OLE2, **arguments)

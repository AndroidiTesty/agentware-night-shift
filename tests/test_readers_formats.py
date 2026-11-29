"""Declared charsets, binary documents (PDF, docx) and pages that need JavaScript."""
import io
import zipfile

import pytest

from desk import readers
from desk.readers import build_source, charset_from_content_type, media_type_for, sniff_meta_charset

CZ = "Uzávěrka přihlášek: 15. března 2027, poplatek 1 500 Kč"
JP = "締切: 2027年3月15日"


def _page(body: str, head: str = "") -> str:
    return f"<html><head>{head}<title>Call</title></head><body><p>{body}</p></body></html>"


@pytest.mark.parametrize("codec,label,text", [("cp1250", "windows-1250", CZ), ("iso-8859-2", "ISO-8859-2", CZ),
                                              ("shift_jis", "Shift_JIS", JP)])
def test_meta_charset_is_honoured(codec, label, text):
    data = _page(text, f'<meta charset="{label}">').encode(codec)
    s = build_source("p", "http://x.org/p", data, "html")
    assert text in s.text
    assert not [p for p in s.problems if p.startswith("charset")]


def test_http_equiv_and_http_header_charset():
    data = _page(CZ, '<meta http-equiv="Content-Type" content="text/html; charset=windows-1250">').encode("cp1250")
    assert CZ in build_source("p", "http://x.org/p", data, "html").text
    plain = CZ.encode("iso-8859-2")
    ct = "text/plain; charset=iso-8859-2"
    s = build_source("t", "http://x.org/t.txt", plain, media_type_for("t.txt", ct), charset=charset_from_content_type(ct))
    assert s.text == CZ and not s.problems
    # the HTTP header wins over a wrong <meta>
    data = _page(CZ, '<meta charset="shift_jis">').encode("cp1250")
    assert CZ in build_source("p", "http://x.org/p", data, "html", charset="windows-1250").text


def test_charset_helpers_and_fallback():
    assert charset_from_content_type('text/html; charset="UTF-8"') == "UTF-8"
    assert charset_from_content_type("text/html") is None
    assert sniff_meta_charset(b"<html><head><meta charset=cp1250>") == "cp1250"
    # no declaration: the old fallback (cp1252, flagged) stays
    s = build_source("p", "http://x.org/p", _page("Café 15 March").encode("cp1252"), "html")
    assert "Café" in s.text and "charset: not valid UTF-8, decoded as cp1252" in s.problems
    # an unknown declared charset is named and ignored
    s = build_source("p", "http://x.org/p", _page("15 March", '<meta charset="klingon-8">').encode(), "html")
    assert any("unknown" in p for p in s.problems) and "15 March" in s.text
    # a declaration the bytes do not match falls back with a problem
    s = build_source("p", "http://x.org/p", "Termín ".encode("utf-8") + b"\x81", "txt", charset="windows-1252")
    assert any("does not decode as the declared" in p for p in s.problems)
    # a UTF-8 byte-order mark wins over a declaration
    s = build_source("p", "http://x.org/p", b"\xef\xbb\xbf" + CZ.encode(), "txt", charset="windows-1250")
    assert s.text == CZ


def _pdf(text: str) -> bytes:
    """A minimal valid one-page PDF with one line of text (uncompressed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


def test_pdf_without_pypdf_is_a_clear_problem_not_garbage(monkeypatch):
    monkeypatch.setattr(readers, "pdf_text", lambda data: None)
    monkeypatch.setattr(readers, "_has_pypdf", lambda: False)
    for name, mt in (("call.pdf", media_type_for("call.pdf")),
                     ("https://x.org/download?id=7", media_type_for("download", "application/pdf"))):
        s = build_source("d", name, _pdf("Deadline: 15 March 2027"), mt)
        assert s.text == "" and s.raw == ""
        assert s.problems == ("binary document (pdf), text not extracted; not read "
                              "(install the [pdf] extra to read PDFs)",)
        assert not any(p.startswith("charset") for p in s.problems)


def test_pdf_text_with_pypdf():
    pytest.importorskip("pypdf")
    s = build_source("d", "call.pdf", _pdf("Deadline: 15 March 2027"), "pdf")
    assert "Deadline: 15 March 2027" in s.text
    assert s.problems == ("binary document (pdf): text extracted by code with pypdf",)


def _docx(paras: list[str]) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


def test_docx_text_with_the_standard_library_and_other_binaries():
    s = build_source("d", "call.docx", _docx(["Grant call", "Applications close 1 April 2027."]),
                     media_type_for("call.docx"))
    assert s.text == "Grant call\nApplications close 1 April 2027." and s.media_type == "docx"
    s = build_source("d", "logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 50, "txt")
    assert s.text == "" and s.problems[0].startswith("binary document (binary), text not extracted")
    s = build_source("d", "old.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 50, "txt")
    assert "legacy Office document" in s.problems[0]


def test_javascript_only_page_gets_one_warning():
    spa = (b'<html><head><title>Call</title></head><body><div id="root"></div>'
           b'<script src="/app.js"></script><noscript>You need to enable JavaScript to run this app.'
           b'</noscript></body></html>')
    s = build_source("spa", "https://x.org/call", spa, "html")
    js = [p for p in s.problems if p.startswith("page needs JavaScript")]
    assert len(js) == 1
    # a normal page with a small script, or a short page without scripts, is not flagged
    ok = _page("Deadline 15 March 2027.").replace("</body>", "<script>var a=1;</script></body>")
    assert not any(p.startswith("page needs") for p in build_source("p", "https://x.org/p", ok.encode(), "html").problems)
    words = " ".join(["word"] * 60)
    big = _page(words).replace("</body>", '<div id="root"></div><script src="/a.js"></script></body>')
    assert not any(p.startswith("page needs") for p in build_source("p", "https://x.org/p", big.encode(), "html").problems)

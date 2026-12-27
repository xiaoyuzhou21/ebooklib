import zipfile

import pytest
from lxml import etree, html

from ebooklib import epub, utils


@pytest.mark.parametrize(
    "declaration",
    [
        "",
        '<?xml version="1.0"?>',
        '<?xml version="1.0" encoding="utf-8"?>',
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<?xml version="1.0" encoding="iso-8859-1"?>',
    ],
)
@pytest.mark.parametrize("as_bytes", [False, True])
def test_html_encoding_roundtrip(tmp_path, declaration, as_bytes):
    # Unicode has already been decoded. Both inputs use the parser's UTF-8.
    text = (
        declaration + '<html xmlns="http://www.w3.org/1999/xhtml">'
        "<head><title>Input title</title></head><body>"
        '<p id="content">Café 中文 😀 &amp; tea</p></body></html>'
    )
    content = text.encode("utf-8") if as_bytes else text
    assert utils.parse_html_string(content).xpath("//p")[0].text == "Café 中文 😀 & tea"
    book = epub.EpubBook()
    book.set_identifier("synthetic-encoding")
    book.set_title("Synthetic book")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name="chapter.xhtml")
    chapter.set_content(content)
    style = epub.EpubItem(uid="css", file_name="style.css", media_type="text/css", content="p { color: black; }")
    chapter.add_item(style)
    book.add_item(style)
    book.add_item(chapter)
    book.spine = [chapter]
    book.toc = [chapter]
    book.add_item(epub.EpubNav())
    output = tmp_path / "book.epub"
    assert epub.write_epub(output, book)
    with zipfile.ZipFile(output) as archive:
        written = archive.read("EPUB/chapter.xhtml")
        parsed = utils.parse_html_string(written)
        assert parsed.xpath("//p")[0].text == "Café 中文 😀 & tea"
        assert parsed.xpath("//link/@href") == ["style.css"]
    restored = epub.read_epub(output)
    restored_chapter = restored.get_item_with_href("chapter.xhtml")
    assert restored_chapter is not None
    assert "Café 中文 😀 & tea" in utils.parse_html_string(restored_chapter.get_content()).text_content()
    rewritten = tmp_path / "rewritten.epub"
    assert epub.write_epub(rewritten, restored)
    with zipfile.ZipFile(rewritten) as archive:
        assert utils.parse_html_string(archive.read("EPUB/chapter.xhtml")).xpath("//p")[0].text == "Café 中文 😀 & tea"


@pytest.mark.parametrize("content", ["<p>Café 中文</p>", b"<p>plain bytes</p>"])
def test_fragment_input_remains_supported(content):
    assert len(utils.parse_html_string(content).xpath("//p")) == 1


def test_existing_recovery_for_invalid_unicode_is_unchanged():
    # Do not encode already-supported input before trying lxml's existing path.
    tree = utils.parse_html_string("<p>before\ud800after</p>")
    original = html.document_fromstring("<p>before\ud800after</p>", parser=html.HTMLParser(encoding="utf-8"))
    assert etree.tostring(tree) == etree.tostring(original)


def _chapter_bytes(declared_encoding, codec, body="Café. 中文", prefix=b""):
    text = (
        f'<?xml version="1.0" encoding="{declared_encoding}"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter</title></head>'
        f"<body><p>{body}</p></body></html>"
    )
    return prefix + text.encode(codec)


@pytest.mark.parametrize(
    "content,expected",
    [
        # UTF-16 with BOM (EPUB 2 permits UTF-16 chapters; see issue #409).
        (_chapter_bytes("utf-16", "utf-16"), "Café. 中文"),
        (_chapter_bytes("utf-16", "utf-16-be", prefix=b"\xfe\xff"), "Café. 中文"),
        # BOM-less UTF-16/UTF-32, detected from the NUL-byte pattern.
        (_chapter_bytes("utf-16", "utf-16-le"), "Café. 中文"),
        (_chapter_bytes("utf-16", "utf-16-be"), "Café. 中文"),
        (_chapter_bytes("utf-32", "utf-32"), "Café. 中文"),
        (_chapter_bytes("utf-32", "utf-32-be", prefix=b"\x00\x00\xfe\xff"), "Café. 中文"),
        (_chapter_bytes("utf-32", "utf-32-le"), "Café. 中文"),
        (_chapter_bytes("utf-32", "utf-32-be"), "Café. 中文"),
        # Legacy encodings declared in the XML declaration.
        (_chapter_bytes("GBK", "gbk"), "Café. 中文"),
        (_chapter_bytes("GB18030", "gb18030"), "Café. 中文"),
        (_chapter_bytes("iso-8859-1", "iso-8859-1", body="Café."), "Café."),
        # A GB2312 label on bytes that need the GB18030 superset.
        (_chapter_bytes("GB2312", "gbk", body="镕中文"), "镕中文"),
        # Legacy encoding declared with <meta charset> instead.
        ('<html><head><meta charset="gbk"></head><body><p>Café. 中文</p></body></html>'.encode("gbk"), "Café. 中文"),
    ],
)
def test_non_utf8_chapter_bytes_are_decoded(content, expected):
    tree = utils.parse_html_string(content)
    assert tree.xpath("//p")[0].text == expected
    assert "\ufffd" not in tree.text_content()


@pytest.mark.parametrize("declared_encoding,codec", [("utf-16", "utf-16"), ("GBK", "gbk"), ("utf-8", "utf-8")])
def test_get_content_preserves_non_utf8_chapter(declared_encoding, codec):
    book = epub.EpubBook()
    book.set_identifier("non-utf8-chapter")
    book.set_title("Synthetic book")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name="chapter.xhtml")
    chapter.content = _chapter_bytes(declared_encoding, codec)
    book.add_item(chapter)

    content = chapter.get_content().decode("utf-8")
    assert "Café. 中文" in content
    assert "\ufffd" not in content
    # The chapter markup must not be escaped into visible text.
    assert "&lt;" not in content
    assert "Café. 中文" in chapter.get_body_content().decode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        # Unknown or non-text declared encodings are not honoured.
        b'<?xml version="1.0" encoding="x-nope-123"?><html><body><p>Caf\xe9</p></body></html>',
        b'<?xml version="1.0" encoding="zip"?><html><body><p>Caf\xe9</p></body></html>',
        b'<?xml version="1.0" encoding="base64"?><html><body><p>Caf\xe9</p></body></html>',
        b"<html><body><p>Caf\xe9</p></body></html>",
    ],
)
def test_undeclared_or_disallowed_encoding_is_not_honoured(content):
    # The bytes are left to the UTF-8 parser exactly as before: depending on
    # the lxml version that either raises or substitutes U+FFFD, but the
    # declared non-text codec is never used to decode them.
    try:
        tree = utils.parse_html_string(content)
    except UnicodeDecodeError:
        return
    assert "Caf\ufffd" in tree.text_content()


def test_xml_declaration_chapter_does_not_write_empty(tmp_path):
    book = epub.EpubBook()
    book.set_identifier("direct-writer")
    book.set_title("Direct writer")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name="chapter.xhtml")
    chapter.content = '<?xml version="1.0" encoding="utf-8"?><html><body><p>Keep this body</p></body></html>'
    book.add_item(chapter)
    book.spine = [chapter]
    book.toc = [chapter]
    book.add_item(epub.EpubNav())
    output = tmp_path / "book.epub"
    assert epub.write_epub(output, book)
    with zipfile.ZipFile(output) as archive:
        assert b"Keep this body" in archive.read("EPUB/chapter.xhtml")

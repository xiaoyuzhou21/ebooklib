# This file is part of EbookLib.
# Copyright (c) 2013 Aleksandar Erkalovic <aerkalov@gmail.com>
#
# EbookLib is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# EbookLib is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with EbookLib.  If not, see <http://www.gnu.org/licenses/>.

import codecs
import io
import mimetypes
import os
import re

from lxml import etree

mimetype_initialised = False


def debug(obj: object) -> None:
    import pprint

    pp = pprint.PrettyPrinter(indent=4)
    pp.pprint(obj)


def parse_string(s: str | bytes) -> etree._ElementTree:
    parser = etree.XMLParser(recover=True, resolve_entities=False)
    if isinstance(s, str):
        tree = etree.parse(io.BytesIO(s.encode("utf-8")), parser=parser)
    else:
        tree = etree.parse(io.BytesIO(s), parser=parser)

    return tree


# UTF-32 BOMs must be checked before UTF-16: the UTF-32-LE BOM starts with
# the UTF-16-LE BOM.
_BOM_ENCODINGS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

_XML_ENCODING_RE = re.compile(
    rb"""^\s*<\?xml\s[^>]*?\bencoding\s*=\s*["']\s*([A-Za-z0-9._:-]+)\s*["']""",
    re.IGNORECASE,
)
_META_CHARSET_RE = re.compile(
    rb"""<meta\s[^>]*?\bcharset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""",
    re.IGNORECASE,
)

# Only text encodings may be honoured from a declaration. This keeps names
# such as "zip", "base64" or "rot13" (which Python also knows as codecs)
# from being used to decode chapter bytes. Canonical codec names are
# normalised to use "-" before the prefix check.
_ALLOWED_ENCODING_PREFIXES = (
    "ascii",
    "big5",
    "cp",
    "euc-",
    "gb",
    "hz",
    "iso2022",
    "iso8859",
    "johab",
    "koi8",
    "mac-",
    "shift-jis",
    "windows-",
)
_ALLOWED_UTF_ENCODINGS = {"utf-8", "utf-16", "utf-16-be", "utf-16-le", "utf-32", "utf-32-be", "utf-32-le"}


def _is_allowed_text_encoding(name: str) -> bool:
    try:
        canonical = codecs.lookup(name).name.replace("_", "-")
    except LookupError:
        return False
    if canonical.startswith("utf-"):
        return canonical in _ALLOWED_UTF_ENCODINGS
    return canonical.startswith(_ALLOWED_ENCODING_PREFIXES)


def _decode_html_bytes(data: bytes, encoding: str) -> bytes:
    """Decode ``data`` with ``encoding`` and return UTF-8 bytes for the parser.

    A strict decode is tried first. For the GB family, GB18030 is tried as a
    secondary fallback (chapters labelled GB2312/GBK in the wild frequently
    contain characters outside the labelled subset). If every strict decode
    fails, undecodable bytes are replaced rather than losing the whole
    chapter, matching the HTML parser's recovery behaviour.
    """
    candidates = [encoding]
    if encoding.lower().replace("_", "-") in {"gb2312", "gbk"}:
        candidates.append("gb18030")
    for candidate in candidates:
        try:
            text = data.decode(candidate)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    else:
        text = data.decode(candidates[-1], errors="replace")
    return text.lstrip("\ufeff").encode("utf-8")


def _detect_nul_encoding(data: bytes) -> str | None:
    """Detect BOM-less UTF-16/UTF-32 markup from its NUL-byte pattern.

    XHTML documents start with ASCII markup (``<?xml``, ``<html`` ...), so in
    UTF-16/32 the first code units are ASCII characters padded with NUL
    bytes. Requiring the first units to decode to ASCII markup starting with
    ``<`` keeps arbitrary binary data from being misdetected.
    """
    for encoding, unit_size in (("utf-32-le", 4), ("utf-32-be", 4), ("utf-16-le", 2), ("utf-16-be", 2)):
        sample = data[:64]
        sample = sample[: len(sample) - (len(sample) % unit_size)]
        if len(sample) < unit_size * 4:
            continue
        try:
            text = sample.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in text:
            continue
        if all(ord(char) < 128 for char in text[:4]) and text.lstrip(" \t\r\n").startswith("<"):
            return encoding
    return None


def _normalize_html_bytes(data: bytes) -> bytes:
    """Return UTF-8 bytes for the HTML parser, honouring non-UTF-8 chapters.

    EPUB 2 permits UTF-16 chapters, and some books declare legacy encodings
    such as GBK/GB18030. Forcing UTF-8 on those bytes corrupts or empties
    the chapter. Detection order: byte order mark, BOM-less UTF-16/32 NUL
    pattern, then -- only if the bytes are not valid UTF-8 -- an allowlisted
    encoding declared in the XML declaration or a ``<meta charset>`` tag.
    Valid UTF-8 is returned unchanged, so existing books (including ones
    whose declaration does not match their UTF-8 bytes) parse exactly as
    before. Bytes that are neither valid UTF-8 nor covered by an allowed
    declaration are also returned unchanged, preserving previous behaviour.
    """
    for bom, encoding in _BOM_ENCODINGS:
        if data.startswith(bom):
            return _decode_html_bytes(data, encoding)

    nul_encoding = _detect_nul_encoding(data)
    if nul_encoding is not None:
        return _decode_html_bytes(data, nul_encoding)

    head = data[:1024]
    match = _XML_ENCODING_RE.search(head) or _META_CHARSET_RE.search(head)
    if match is None:
        return data
    declared = match.group(1).decode("ascii")
    if not _is_allowed_text_encoding(declared):
        return data
    if codecs.lookup(declared).name in {"ascii", "utf-8"}:
        return data

    # A declaration is only honoured for bytes that are not valid UTF-8, so
    # books whose UTF-8 bytes carry a stale declaration keep parsing as-is.
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return _decode_html_bytes(data, declared)
    return data


def parse_html_string(s: str | bytes):
    from lxml import html

    utf8_parser = html.HTMLParser(encoding="utf-8")

    if isinstance(s, bytes):
        s = _normalize_html_bytes(s)

    try:
        html_tree = html.document_fromstring(s, parser=utf8_parser)
    except ValueError:
        if not isinstance(s, str):
            raise
        # lxml rejects Unicode input with an XML encoding declaration. Retry
        # with UTF-8 while preserving the existing parser path for other input.
        html_tree = html.document_fromstring(s.encode("utf-8"), parser=utf8_parser)

    return html_tree


def guess_type(extenstion: str) -> tuple[str | None, str | None]:
    global mimetype_initialised

    if not mimetype_initialised:
        mimetypes.init()
        mimetypes.add_type("application/xhtml+xml", ".xhtml")
        mimetype_initialised = True

    return mimetypes.guess_type(extenstion)


def create_pagebreak(pageref: str, label: str | None = None, html: bool = True) -> etree._Element | str:
    from ebooklib.consts import NAMESPACES

    pageref_attributes = {
        f"{{{NAMESPACES['EPUB']}}}type": "pagebreak",
        "title": pageref,
        "id": pageref,
    }

    pageref_elem = etree.Element("span", pageref_attributes, nsmap={"epub": NAMESPACES["EPUB"]})

    if label:
        pageref_elem.text = label

    if html:
        return etree.tostring(pageref_elem, encoding="unicode")

    return pageref_elem


def get_headers(elem) -> str | None:
    for n in range(1, 7):
        headers = elem.xpath(f"./h{n}")

        if len(headers) > 0:
            text = headers[0].text_content().strip()
            if len(text) > 0:
                return text
    return None


def get_pages(item) -> list[tuple[str, str, str]]:
    body = parse_html_string(item.get_body_content())
    pages = []

    for elem in body.iter():
        # epub:type is a list of tokens separated by XML whitespace.
        if "pagebreak" in re.split(r"[ \t\r\n]+", elem.get("epub:type", "")):
            if elem.get("id") is not None:
                _text = None

                if elem.text is not None and elem.text.strip() != "":
                    _text = elem.text.strip()

                if _text is None:
                    _text = elem.get("aria-label")

                if _text is None:
                    _text = get_headers(elem)

                pages.append((item.get_name(), elem.get("id"), _text or elem.get("id")))

    return pages


def get_pages_for_items(items) -> list[tuple[str, str, str]]:
    pages_from_docs = [get_pages(item) for item in items]

    return [item for pages in pages_from_docs for item in pages]


class Directory:
    """Reads files from an unpacked EPUB directory, using the same interface as ZipFile."""

    def __init__(self, directory_path: str | os.PathLike) -> None:
        self.directory_path = directory_path

    def read(self, subname: str) -> bytes:
        """Read the file ``subname`` relative to the EPUB directory and return its bytes.

        ``subname`` typically comes from OPF manifest ``href`` attributes, which are
        attacker-controlled and URL-decoded, so the resolved path must stay inside the
        EPUB directory.

        :param subname: Path of the file, relative to the EPUB directory.
        :returns: Raw content of the file.
        :raises OSError: If ``subname`` escapes the EPUB directory (path traversal,
            e.g. ``"../../secret"``), or if the file cannot be read.
        """
        # Guard against path traversal (e.g. "../../secret") escaping the EPUB directory.
        base_path = os.path.realpath(self.directory_path)
        full_path = os.path.realpath(os.path.join(base_path, subname))

        if os.path.commonpath([base_path, full_path]) != base_path:
            raise OSError(f"Invalid path, escapes the source directory: {subname!r}")

        with open(full_path, "rb") as fp:
            return fp.read()

    def close(self) -> None:
        pass

"""Parse source bytes into ordered text sections with citation locations."""

import re
import unicodedata
from importlib.metadata import version
from io import BytesIO

from bs4 import BeautifulSoup
from pypdf import PdfReader


def parser_identity(kind: str) -> str:
    if kind == "pdf":
        return f"pdf-v1:pypdf-{version('pypdf')}"
    if kind == "html":
        return f"html-v3:beautifulsoup4-{version('beautifulsoup4')}"
    return "markdown-v1"


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(c for c in text if c in "\n\t" or not unicodedata.category(c).startswith("C"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in text.split("\n"))).strip()


def _markdown_sections(data: bytes) -> list[dict]:
    sections = []
    heading = None
    lines = []
    fence = None
    start_line = 1

    def append_section():
        text = clean_text("\n".join(lines))
        if text:
            sections.append({"heading": heading, "start_line": start_line, "text": text})

    for line_number, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            token, suffix = marker.groups()
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not suffix.strip():
                fence = None
        match = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*$", line) if fence is None else None
        if match:
            append_section()
            heading = match[1]
            lines = []
            start_line = line_number
        lines.append(line)
    append_section()
    return sections


def _pdf_sections(data: bytes) -> list[dict]:
    reader = PdfReader(BytesIO(data))
    return [{"page": i, "text": clean_text(page.extract_text() or "")}
            for i, page in enumerate(reader.pages, 1)]


def _html_text(region) -> str:
    for link in region.select("br"):
        link.replace_with("\n")
    for block in region.select("h1,h2,h3,h4,h5,h6,p,li,tr,.P,.SECTION,.SUBPART"):
        block.insert_before("\n")
        block.append("\n")
    for cell in region.select("th,td"):
        cell.insert_after(" | ")
    for section_number in region.select(".SECTNO"):
        section_number.insert_after(" ")
    # Keep inline elements in sentence order. Block boundaries above preserve paragraphs and rows.
    return clean_text(region.get_text())


def _html_sections(data: bytes) -> list[dict]:
    soup = BeautifulSoup(data, "html.parser")
    for element in soup.select("script, style, template, noscript, nav, footer, aside, [hidden], [aria-hidden=true]"):
        element.decompose()
    rules = soup.select(".CFRGRANULE .SECTION")
    if rules:
        sections = []
        for rule in rules:
            number = rule.select_one(".SECTNO")
            subject = rule.select_one(".SUBJECT")
            if number and subject:
                reference = number.get_text(" ", strip=True)
                heading = f"{reference} {subject.get_text(' ', strip=True)}"
                sections.append({"heading": heading, "section_reference": reference, "text": _html_text(rule)})
        if sections:
            return sections

    articles = soup.select("main .content")
    if articles:
        sections = []
        heading = anchor = None
        blocks = []

        def append_section():
            if blocks:
                section = {"text": clean_text("\n\n".join(blocks))}
                if heading:
                    section["heading"] = heading
                if anchor:
                    section["anchor"] = anchor
                sections.append(section)

        for article in articles:
            for block in article.find_all(recursive=False):
                if block.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                    append_section()
                    heading = block.get_text(" ", strip=True)
                    anchor = block.get("id")
                    blocks = []
                text = _html_text(block)
                if text:
                    blocks.append(text)
        if sections or blocks:
            append_section()
            return sections

    region = soup.select_one("main, article, [role=main]") or soup.body
    return [{"text": _html_text(region)}] if region is not None else []


def parse(kind: str, data: bytes) -> list[dict]:
    parser = {"md": _markdown_sections, "pdf": _pdf_sections, "html": _html_sections}[kind]
    sections = parser(data)
    if not any(section["text"] for section in sections):
        raise ValueError("No extractable text found")
    return sections

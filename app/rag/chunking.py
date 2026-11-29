"""Turns a policy markdown file into chunks: one chunk per '## N. Heading' section.
The chunk id (for example 'baggage#2') is also the citation the model must use."""

import re
from dataclasses import dataclass
from pathlib import Path

SECTION = re.compile(r"^##\s+(\d+)\.\s+(.+?)\s*$")


@dataclass(frozen=True)
class Chunk:
    id: str       # 'cancellation_refund#2'
    doc: str      # file name without extension
    title: str    # the '# ' title of the document
    section: str  # the '## N. ' heading text
    text: str


def parse_markdown(stem: str, text: str) -> list[Chunk]:
    title = stem
    chunks: list[Chunk] = []
    number = heading = None
    body: list[str] = []

    def flush() -> None:
        if number is not None and body:
            chunks.append(Chunk(f"{stem}#{number}", stem, title, heading, " ".join(body).strip()))

    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("# "):
            title = line[2:].strip()
            continue
        match = SECTION.match(line)
        if match:
            flush()
            number, heading, body = match.group(1), match.group(2), []
            continue
        if line and number is not None:
            body.append(line)
    flush()
    return chunks


def load_chunks(folder: str | Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(Path(folder).glob("*.md")):
        chunks.extend(parse_markdown(path.stem, path.read_text(encoding="utf-8")))
    return chunks
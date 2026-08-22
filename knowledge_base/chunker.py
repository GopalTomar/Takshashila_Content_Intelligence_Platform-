"""Structure-aware chunking.

Fixed-width chunking cuts arguments in half. This splitter works on the document's own
structure — headings, then paragraphs, then sentences — and only falls back to a hard
character cut when a single sentence exceeds the maximum. Adjacent paragraphs are merged
while they stay lexically coherent, which keeps a policy argument inside one chunk.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from config.settings import settings
from utils.text import jaccard, normalise_whitespace, sentences, tokenise, STOPWORDS

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass
class Chunk:
    index: int
    text: str
    heading: Optional[str] = None
    metadata: Dict[str, object] = field(default_factory=dict)

    @property
    def char_count(self) -> int:
        return len(self.text)


def _content_tokens(text: str) -> List[str]:
    return [token for token in tokenise(text) if token not in STOPWORDS]


def _split_blocks(text: str) -> List[tuple[Optional[str], str]]:
    """Return (heading, paragraph) pairs, carrying the nearest heading downwards."""
    blocks: List[tuple[Optional[str], str]] = []
    heading: Optional[str] = None
    for raw_block in normalise_whitespace(text).split("\n\n"):
        block = raw_block.strip()
        if not block:
            continue
        match = HEADING_RE.match(block)
        if match:
            heading = match.group(2).strip()
            continue
        if len(block) < 90 and block.endswith(":"):
            heading = block.rstrip(":").strip()
            continue
        blocks.append((heading, block))
    return blocks


def _split_long_paragraph(paragraph: str, max_chars: int) -> List[str]:
    parts: List[str] = []
    current = ""
    for sentence in sentences(paragraph) or [paragraph]:
        if len(sentence) > max_chars:
            if current:
                parts.append(current.strip())
                current = ""
            for start in range(0, len(sentence), max_chars):
                parts.append(sentence[start : start + max_chars].strip())
            continue
        if len(current) + len(sentence) + 1 > max_chars:
            parts.append(current.strip())
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current.strip():
        parts.append(current.strip())
    return [part for part in parts if part]


def chunk_text(
    text: str,
    target_chars: Optional[int] = None,
    max_chars: Optional[int] = None,
    overlap_chars: Optional[int] = None,
    coherence_threshold: float = 0.08,
) -> List[Chunk]:
    """Split `text` into coherent chunks, each tagged with its nearest heading."""
    target = target_chars or settings.chunk_target_chars
    maximum = max_chars or settings.chunk_max_chars
    overlap = overlap_chars or settings.chunk_overlap_chars

    body = normalise_whitespace(text)
    if not body:
        return []
    # Remove table-of-contents dotted leaders and long numeric/section-number runs that add
    # no meaning and hurt both retrieval (noisy tokens) and generation (models echo them).
    body = re.sub(r"\.{3,}", " ", body)
    body = re.sub(r"(?:\b\d+\.){4,}\d*", " ", body)
    body = re.sub(r"\b\d+\.\d+(?:\.\d+)*\.?\b", " ", body)  # section numbers: 1.1.2, 2.3.1
    body = re.sub(r"(\b[\w.]{1,6}\b)(?:\s+\1\b){3,}", r"\1", body)
    body = re.sub(r"[ \t]{2,}", " ", body).strip()
    if not body:
        return []

    chunks: List[Chunk] = []
    buffer = ""
    buffer_heading: Optional[str] = None
    previous_tokens: List[str] = []

    def flush() -> None:
        nonlocal buffer, buffer_heading, previous_tokens
        if buffer.strip():
            chunks.append(Chunk(index=len(chunks), text=buffer.strip(), heading=buffer_heading))
        buffer = ""
        previous_tokens = []

    for heading, paragraph in _split_blocks(body):
        for piece in _split_long_paragraph(paragraph, maximum):
            tokens = _content_tokens(piece)
            coherent = jaccard(previous_tokens, tokens) >= coherence_threshold if previous_tokens else True
            same_heading = heading == buffer_heading or buffer_heading is None

            if not buffer:
                buffer, buffer_heading = piece, heading
            elif len(buffer) + len(piece) + 2 <= maximum and same_heading and (len(buffer) < target or coherent):
                buffer = f"{buffer}\n\n{piece}"
            else:
                tail = buffer[-overlap:] if overlap and len(buffer) > overlap else ""
                flush()
                buffer_heading = heading
                buffer = f"{tail}\n\n{piece}".strip() if tail and same_heading else piece
            previous_tokens = tokens
    flush()

    for position, chunk in enumerate(chunks):
        chunk.index = position
        chunk.metadata["char_count"] = chunk.char_count
    return chunks


def chunk_document(document: Dict[str, object]) -> List[Chunk]:
    """Chunk a knowledge-base document, prefixing the title for retrieval context."""
    title = str(document.get("title") or "").strip()
    body = str(document.get("body") or "")
    chunks = chunk_text(body)
    if not chunks and title:
        chunks = [Chunk(index=0, text=title, heading=None)]
    for chunk in chunks:
        chunk.metadata.update(
            {
                "title": title,
                "source_type": document.get("source_type"),
                "url": document.get("url"),
                "author": document.get("author"),
                "programme": document.get("programme"),
                "created_at": document.get("created_at"),
            }
        )
        if title and not chunk.text.lower().startswith(title.lower()[:40]):
            chunk.text = f"{title}\n\n{chunk.text}" if chunk.index == 0 else chunk.text
    return chunks

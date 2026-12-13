"""Lexical (TF-IDF) retrieval over knowledge-base chunks.

This is deliberately simple and honest: it ranks by term overlap, not semantic similarity. An embedding
adapter (pgvector) can replace `rank` without changing callers. Retrieval results are cited by document title
and chunk index; nothing here infers clinical equivalence between medicines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import linear_kernel


@dataclass(frozen=True)
class Chunk:
    document_id: str
    title: str
    index: int
    text: str


def chunk_text(text: str, max_chars: int = 900, overlap: int = 150) -> list[str]:
    """Paragraph-aware chunking with a character cap and a small overlap between consecutive chunks."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    buf = ""
    for p in paras:
        while len(p) > max_chars:  # very long paragraph: hard split
            head, p = p[:max_chars], p[max_chars - overlap :]
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(head)
        if len(buf) + len(p) + 2 <= max_chars:
            buf = f"{buf}\n\n{p}" if buf else p
        else:
            if buf:
                chunks.append(buf)
            buf = (buf[-overlap:] + "\n\n" + p) if buf and overlap else p
    if buf:
        chunks.append(buf)
    return chunks


def rank(query: str, chunks: list[Chunk], k: int = 4, min_score: float = 0.05) -> list[tuple[Chunk, float]]:
    if not chunks or not query.strip():
        return []
    vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), sublinear_tf=True)
    try:
        matrix = vec.fit_transform([c.text for c in chunks] + [query])
    except ValueError:  # empty vocabulary (only stop words)
        return []
    scores = linear_kernel(matrix[-1], matrix[:-1]).ravel()
    order = scores.argsort()[::-1][:k]
    return [(chunks[i], float(scores[i])) for i in order if scores[i] >= min_score]

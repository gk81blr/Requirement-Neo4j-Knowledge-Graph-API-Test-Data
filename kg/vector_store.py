"""Vector RAG over kb/*.md (domain notes).

Chunks = one '## ' section each. Embeddings: OpenAI text-embedding-3-small, cached in .cache/kb_index.json
(re-embedded only when a KB file changes). Without an OpenAI key it falls back to keyword overlap scoring.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass

from kg import config


@dataclass
class Chunk:
    source: str
    heading: str
    text: str
    score: float = 0.0

    @property
    def label(self) -> str:
        return f"{self.source}#{self.heading}"


def chunks() -> list[Chunk]:
    out = []
    for path in sorted(config.KB_DIR.glob("*.md")):
        parts = re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.M)
        for part in parts[1:]:
            heading, _, body = part.partition("\n")
            out.append(Chunk(path.name, heading.strip(), body.strip()))
    return out


def _embed(texts: list[str]) -> list[list[float]]:
    from openai import OpenAI
    client = OpenAI(api_key=config.OPENAI_API_KEY, timeout=config.LLM_TIMEOUT, max_retries=2)
    resp = client.embeddings.create(model=config.EMBED_MODEL, input=texts)
    return [d.embedding for d in resp.data]


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1.0)


def _index(cs: list[Chunk]) -> list[list[float]]:
    digest = hashlib.sha256("".join(c.label + c.text for c in cs).encode()).hexdigest()
    cache = config.CACHE / "kb_index.json"
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("digest") == digest and data.get("model") == config.EMBED_MODEL:
            return data["vectors"]
    vectors = _embed([f"{c.heading}\n{c.text}" for c in cs])
    config.CACHE.mkdir(exist_ok=True)
    cache.write_text(json.dumps({"digest": digest, "model": config.EMBED_MODEL, "vectors": vectors}),
                     encoding="utf-8")
    return vectors


_WORD = re.compile(r"[a-z0-9]{3,}")


def _keyword_score(query: str, text: str) -> float:
    q, t = set(_WORD.findall(query.lower())), set(_WORD.findall(text.lower()))
    return len(q & t) / (len(t) ** 0.5 or 1.0)


def search(query: str, k: int = 4, use_embeddings: bool | None = None) -> tuple[list[Chunk], str]:
    """Top-k KB chunks for the query. Returns (chunks, method)."""
    cs = chunks()
    use = bool(config.OPENAI_API_KEY) if use_embeddings is None else use_embeddings
    if use:
        vectors = _index(cs)
        qv = _embed([query[:24000]])[0]
        for c, v in zip(cs, vectors):
            c.score = round(_cos(qv, v), 4)
        method = f"cosine/{config.EMBED_MODEL}"
    else:
        for c in cs:
            c.score = round(_keyword_score(query, c.heading + " " + c.text), 4)
        method = "keyword-overlap (offline)"
    return sorted(cs, key=lambda c: c.score, reverse=True)[:k], method


def to_prompt(cs: list[Chunk]) -> str:
    return "\n\n".join(f"[kb:{c.label}] (score {c.score})\n{c.text}" for c in cs)

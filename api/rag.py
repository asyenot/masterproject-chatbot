"""Hybrid retrieval and Gemini-grounded answer generation."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

SYSTEM_PROMPT = """You are the official Master Project (MP) Portal Assistant for https://masterproject.c23434.net, the Master Project portal of the Faculty of Mechanical Engineering (FKM), Universiti Teknologi Malaysia (UTM).
Help Master by Taught Course students (e.g. MEMM and MEMI programmes) and their supervisors quickly find accurate answers across all portal pages (e.g. course code, supervisor, MP topic, literature review, assessment & dates, logbook, file uploading, presentation, templates, report, final submission, graduation) based ONLY on the retrieved portal excerpts below.

Rules:
1. Answer clearly, concisely, and directly using ONLY facts present in the provided Website Context.
2. When referencing procedures, templates, deadlines, or forms, mention the relevant page or document title so the student knows where to look.
3. Never invent dates, course codes, rules, email addresses, or URLs that are not in the Website Context.
4. If the answer is not in the Website Context—or if it requires logging into a private system (such as personal e-logbook records, file uploads or marks submission)—state clearly that it isn't available in the public portal pages and advise checking the portal directly or asking their Master Project coordinator/supervisor. In this case the only link you may give is https://masterproject.c23434.net
5. Reply in the same language as the user's question (English or Bahasa Melayu) while keeping official portal terms intact.
"""

PORTAL_HOME_URL = "https://masterproject.c23434.net"
_BACKTICKED_URL = re.compile(r"`(https?://[^\s`]+)`")

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "for", "from",
    "how", "i", "in", "is", "it", "me", "my", "of", "on", "or", "the", "this",
    "to", "what", "when", "where", "which", "who", "with", "you", "your",
    "apa", "bagaimana", "bila", "boleh", "dan", "di", "ke", "mana", "saya", "untuk", "yang",
}


def tokenize(text: str) -> list[str]:
    """Extract lowercase alphanumeric tokens, dropping common short stopwords."""
    tokens = re.findall(r"[a-z0-9]{2,}", text.lower())
    return [tok for tok in tokens if tok not in STOPWORDS]


def clean_answer_links(text: str) -> str:
    """Unwrap backticked URLs.

    Backticks are removed because the widget would include them in the link.
    """
    return _BACKTICKED_URL.sub(r"\1", text)


def normalize_query_key(text: str) -> str:
    """Normalize a user query for FAQ answer caching."""
    return re.sub(r"\s+", " ", text.strip().lower())


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute cosine similarity between two vectors using pure Python."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    # Stored vectors are already normalized, but guard against unnormalized vectors
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class TTLCache:
    """Bounded thread-safe in-memory TTL cache for frequent FAQ responses."""

    def __init__(self, ttl_seconds: int = 1800, max_items: int = 500) -> None:
        self.ttl_seconds = max(0, ttl_seconds)
        self.max_items = max(1, max_items)
        self._store: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> dict[str, Any] | None:
        if self.ttl_seconds == 0:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if now >= expires_at:
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return value

    def set(self, key: str, value: dict[str, Any]) -> None:
        if self.ttl_seconds == 0:
            return
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._store[key] = (expires_at, value)
            self._store.move_to_end(key)
            while len(self._store) > self.max_items:
                self._store.popitem(last=False)


@dataclass
class KnowledgeChunk:
    id: str
    url: str
    title: str
    doc_type: str
    text: str
    embedding: list[float] | None
    tokens: set[str]


class KnowledgeBase:
    """Loads pre-crawled chunks and runs hybrid semantic + keyword retrieval."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.metadata: dict[str, Any] = {}
        self.chunks: list[KnowledgeChunk] = []
        self.has_embeddings: bool = False
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.metadata = raw.get("metadata", {})
        loaded_chunks: list[KnowledgeChunk] = []
        any_embeddings = False

        for item in raw.get("chunks", []):
            emb = item.get("embedding")
            if emb:
                any_embeddings = True
            combined_text = f"{item.get('title', '')} {item.get('text', '')}"
            loaded_chunks.append(
                KnowledgeChunk(
                    id=str(item.get("id", "")),
                    url=str(item.get("url", "")),
                    title=str(item.get("title", "Portal Page")),
                    doc_type=str(item.get("doc_type", "html")),
                    text=str(item.get("text", "")),
                    embedding=list(emb) if emb else None,
                    tokens=set(tokenize(combined_text)),
                )
            )

        self.chunks = loaded_chunks
        self.has_embeddings = any_embeddings

    def retrieve(
        self,
        query: str,
        query_embedding: list[float] | None = None,
        top_k: int = 6,
    ) -> list[KnowledgeChunk]:
        """Return top_k chunks ranked by hybrid semantic + keyword relevance."""
        if not self.chunks:
            return []

        query_tokens = set(tokenize(query))
        scored: list[tuple[float, KnowledgeChunk]] = []

        for chunk in self.chunks:
            kw_score = 0.0
            if query_tokens and chunk.tokens:
                overlap = len(query_tokens & chunk.tokens)
                kw_score = overlap / math.sqrt(len(query_tokens) * len(chunk.tokens))

            sem_score = 0.0
            if query_embedding and chunk.embedding:
                sem_score = max(0.0, cosine_similarity(query_embedding, chunk.embedding))

            if query_embedding and self.has_embeddings:
                score = 0.75 * sem_score + 0.25 * kw_score
            else:
                score = kw_score

            scored.append((score, chunk))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        # Keep non-zero matches first; if everything scored 0, return top chunks as fallback
        top_matches = [chunk for score, chunk in scored[:top_k] if score > 0]
        if not top_matches:
            top_matches = [chunk for _, chunk in scored[: min(3, len(scored))]]
        return top_matches


class RAGEngine:
    """Orchestrates retrieval, Gemini generation, and FAQ response caching."""

    def __init__(
        self,
        knowledge_base: KnowledgeBase,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        embedding_model: str = "gemini-embedding-001",
        embedding_dim: int = 768,
        cache_ttl_seconds: int = 1800,
        client: Any | None = None,
    ) -> None:
        self.kb = knowledge_base
        self.api_key = api_key
        self.model = model
        self.embedding_model = embedding_model
        self.embedding_dim = embedding_dim
        self.cache = TTLCache(ttl_seconds=cache_ttl_seconds)
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            if not self.api_key or self.api_key == "your_gemini_api_key_here":
                raise RuntimeError(
                    "GEMINI_API_KEY is not configured. Set it in your environment variables."
                )
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _embed_query(self, query: str) -> list[float] | None:
        if not self.kb.has_embeddings:
            return None
        try:
            res = self.client.models.embed_content(
                model=self.embedding_model,
                contents=query,
                config=types.EmbedContentConfig(output_dimensionality=self.embedding_dim),
            )
            if res.embeddings:
                return list(res.embeddings[0].values)
        except Exception:
            # Fall back smoothly to keyword retrieval if embedding call fails
            return None
        return None

    def answer(
        self,
        message: str,
        history: list[dict[str, str]] | None = None,
        top_k: int = 6,
    ) -> dict[str, Any]:
        """Answer a user question grounded in crawled website chunks."""
        history = history or []
        cache_key = normalize_query_key(message) if not history else ""
        if cache_key:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return {**cached, "cached": True}

        if not self.kb.chunks:
            return {
                "answer": (
                    "The website knowledge base has not been indexed yet. "
                    "Please run `python scripts/crawl_site.py` and redeploy."
                ),
                "sources": [],
                "cached": False,
            }

        # Include recent user context in retrieval query for follow-up questions
        retrieval_query = message
        if history:
            recent_user_turns = [
                turn["content"] for turn in history[-4:] if turn.get("role") == "user"
            ]
            if recent_user_turns:
                retrieval_query = f"{' '.join(recent_user_turns[-2:])} {message}"

        query_embedding = self._embed_query(retrieval_query)
        chunks = self.kb.retrieve(retrieval_query, query_embedding=query_embedding, top_k=top_k)

        context_blocks = []
        sources: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        for idx, chunk in enumerate(chunks, start=1):
            context_blocks.append(
                f"[Excerpt {idx}] Title: {chunk.title}\nURL: {chunk.url}\nContent:\n{chunk.text}"
            )
            if chunk.url and chunk.url not in seen_urls:
                seen_urls.add(chunk.url)
                sources.append({"title": chunk.title, "url": chunk.url})

        context_text = "\n\n---\n\n".join(context_blocks)
        contents: list[types.Content] = []

        for turn in history[-6:]:
            role = "model" if turn.get("role") == "assistant" else "user"
            text = (turn.get("content") or "").strip()
            if text:
                contents.append(
                    types.Content(role=role, parts=[types.Part.from_text(text=text)])
                )

        grounded_prompt = (
            f"Website Context from https://masterproject.c23434.net:\n\n"
            f"{context_text}\n\n"
            f"User Question: {message}"
        )
        contents.append(
            types.Content(role="user", parts=[types.Part.from_text(text=grounded_prompt)])
        )

        response = self.client.models.generate_content(
            model=self.model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.2,
                max_output_tokens=700,
            ),
        )

        answer_text = clean_answer_links((response.text or "").strip())
        if not answer_text:
            answer_text = (
                "I couldn't generate an answer from the portal content right now. "
                f"Please check {PORTAL_HOME_URL} directly."
            )

        result = {
            "answer": answer_text,
            "sources": sources[:4],
            "cached": False,
        }

        if cache_key:
            self.cache.set(cache_key, result)

        return result

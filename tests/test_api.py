"""Automated unit and API tests for the Master Project chatbot."""

from __future__ import annotations

import json
import sys
import tempfile
import types as py_types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

# Provide a lightweight stub when google-genai is not installed in the test environment
if "google.genai" not in sys.modules:
    google_pkg = sys.modules.setdefault("google", py_types.ModuleType("google"))
    genai_mod = py_types.ModuleType("google.genai")
    genai_types_mod = py_types.ModuleType("google.genai.types")

    class _DummyClient:
        def __init__(self, *args, **kwargs):
            pass

    class _DummyContent:
        def __init__(self, role=None, parts=None):
            self.role = role
            self.parts = parts or []

    class _DummyPart:
        @staticmethod
        def from_text(text=""):
            return {"text": text}

    class _DummyGenConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class _DummyEmbedConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    genai_mod.Client = _DummyClient
    genai_types_mod.Content = _DummyContent
    genai_types_mod.Part = _DummyPart
    genai_types_mod.GenerateContentConfig = _DummyGenConfig
    genai_types_mod.EmbedContentConfig = _DummyEmbedConfig
    genai_mod.types = genai_types_mod
    google_pkg.genai = genai_mod
    sys.modules["google.genai"] = genai_mod
    sys.modules["google.genai.types"] = genai_types_mod

from api.rag import KnowledgeBase, RAGEngine, clean_answer_links, cosine_similarity  # noqa: E402
from api.rate_limit import SlidingWindowRateLimiter  # noqa: E402

try:
    from fastapi.testclient import TestClient
    from api.config import Settings
    from api.index import create_app

    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False


SAMPLE_KB = {
    "metadata": {
        "base_url": "https://masterproject.c23434.net/",
        "crawled_at": "2026-12-10T00:00:00+00:00",
        "embedding_model": "gemini-embedding-001",
        "embedding_dim": 3,
        "page_count": 2,
        "chunk_count": 2,
    },
    "chunks": [
        {
            "id": "doc0_chunk0",
            "url": "https://masterproject.c23434.net/template/",
            "title": "Master Project Report Templates",
            "doc_type": "html",
            "text": "Download Word and PDF templates for front cover, complete report, and one-page synopsis.",
            "embedding": [1.0, 0.0, 0.0],
        },
        {
            "id": "doc1_chunk0",
            "url": "https://masterproject.c23434.net/graduation/",
            "title": "Graduation",
            "doc_type": "html",
            "text": "Graduating Master by Taught Course students must clear all Master Project requirements before graduation.",
            "embedding": [0.0, 1.0, 0.0],
        },
    ],
}


class TestRateLimiter(unittest.TestCase):
    def test_allows_up_to_limit_then_blocks(self) -> None:
        limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)
        self.assertEqual(limiter.allow("1.2.3.4"), (True, 0))
        self.assertEqual(limiter.allow("1.2.3.4"), (True, 0))
        allowed, retry_after = limiter.allow("1.2.3.4")
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry_after, 1)
        # Different IP still allowed
        self.assertEqual(limiter.allow("5.6.7.8"), (True, 0))


class TestRAG(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.kb_path = Path(self._tmp.name) / "kb.json"
        self.kb_path.write_text(json.dumps(SAMPLE_KB), encoding="utf-8")
        self.kb = KnowledgeBase(self.kb_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cosine_similarity(self) -> None:
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [1.0, 0.0]), 1.0)
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0)
        self.assertEqual(cosine_similarity([], [1.0]), 0.0)

    def test_answer_links_unwrap_backticks(self) -> None:
        home = "https://masterproject.c23434.net"
        for raw, expected in (
            (f"(see `{home}/template/`).", f"(see {home}/template/)."),
            (f"Check {home}/assessment/, please", f"Check {home}/assessment/, please"),
            (f"[portal]({home}/)", f"[portal]({home}/)"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(clean_answer_links(raw), expected)

    def test_engine_cleans_links_in_generated_answer(self) -> None:
        fake_client = MagicMock()
        fake_client.models.embed_content.return_value = MagicMock(embeddings=[])
        fake_client.models.generate_content.return_value = MagicMock(
            text="Not available. Check `https://masterproject.c23434.net`."
        )
        engine = RAGEngine(self.kb, api_key="test-key", client=fake_client)
        self.assertEqual(
            engine.answer("Unknown topic?")["answer"],
            "Not available. Check https://masterproject.c23434.net.",
        )

    def test_hybrid_retrieval_prefers_matching_chunk(self) -> None:
        results = self.kb.retrieve(
            "Where can I find the report templates?",
            query_embedding=[0.95, 0.05, 0.0],
            top_k=1,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].id, "doc0_chunk0")

    def test_rag_engine_answers_and_caches(self) -> None:
        fake_client = MagicMock()
        emb_item = MagicMock()
        emb_item.values = [1.0, 0.0, 0.0]
        fake_client.models.embed_content.return_value = MagicMock(embeddings=[emb_item])
        fake_client.models.generate_content.return_value = MagicMock(
            text="You can download the report and synopsis templates from Master Project Report Templates."
        )

        engine = RAGEngine(
            knowledge_base=self.kb,
            api_key="test-key",
            client=fake_client,
            cache_ttl_seconds=600,
        )

        first = engine.answer("Where are the report templates?")
        self.assertFalse(first["cached"])
        self.assertIn("templates", first["answer"].lower())
        self.assertEqual(first["sources"][0]["url"], "https://masterproject.c23434.net/template/")

        second = engine.answer("  where are the report templates? ")
        self.assertTrue(second["cached"])
        self.assertEqual(fake_client.models.generate_content.call_count, 1)


@unittest.skipUnless(FASTAPI_AVAILABLE, "fastapi/httpx not installed in local Python environment")
class TestFastAPIEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.kb_path = Path(self._tmp.name) / "kb.json"
        self.kb_path.write_text(json.dumps(SAMPLE_KB), encoding="utf-8")

        fake_client = MagicMock()
        emb_item = MagicMock()
        emb_item.values = [0.0, 1.0, 0.0]
        fake_client.models.embed_content.return_value = MagicMock(embeddings=[emb_item])
        fake_client.models.generate_content.return_value = MagicMock(
            text="Graduating students must complete BEM registration."
        )

        settings = Settings(
            gemini_api_key="test-key",
            gemini_model="gemini-3.5-flash-lite",
            gemini_embedding_model="gemini-embedding-001",
            embedding_dim=3,
            allowed_origins=["https://masterproject.c23434.net"],
            rate_limit_max_requests=2,
            rate_limit_window_seconds=60,
            cache_ttl_seconds=600,
            knowledge_base_path=self.kb_path,
        )
        kb = KnowledgeBase(self.kb_path)
        engine = RAGEngine(kb, api_key="test-key", client=fake_client)
        app = create_app(settings=settings, rag_engine=engine)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_health_and_widget_routes(self) -> None:
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        body = health.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["chunks_loaded"], 2)
        self.assertTrue(body["embeddings_enabled"])

        widget = self.client.get("/widget.js")
        self.assertEqual(widget.status_code, 200)
        self.assertIn("mpc-chatbot-host", widget.text)

    def test_chat_and_rate_limit(self) -> None:
        r1 = self.client.post("/api/chat", json={"message": "Tell me about BEM registration"})
        self.assertEqual(r1.status_code, 200)
        self.assertIn("BEM", r1.json()["answer"])

        r2 = self.client.post("/api/chat", json={"message": "Who needs BEM?"})
        self.assertEqual(r2.status_code, 200)

        r3 = self.client.post("/api/chat", json={"message": "Third request"})
        self.assertEqual(r3.status_code, 429)


if __name__ == "__main__":
    unittest.main()

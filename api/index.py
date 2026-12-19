"""Vercel FastAPI entrypoint for the masterproject.c23434.net chatbot."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from api.config import Settings, load_settings
from api.rag import KnowledgeBase, RAGEngine
from api.rate_limit import SlidingWindowRateLimiter

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"
logger = logging.getLogger(__name__)


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=1000)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=10)


class SourceLink(BaseModel):
    title: str
    url: str


class ChatResponse(BaseModel):
    answer: str
    sources: list[SourceLink]
    cached: bool = False


def get_client_ip(request: Request) -> str:
    """Extract client IP behind Vercel's proxy headers."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def create_app(
    settings: Settings | None = None,
    rag_engine: RAGEngine | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Build and configure the FastAPI application."""
    cfg = settings or load_settings()
    kb = KnowledgeBase(cfg.knowledge_base_path)
    engine = rag_engine or RAGEngine(
        knowledge_base=kb,
        api_key=cfg.gemini_api_key,
        model=cfg.gemini_model,
        embedding_model=cfg.gemini_embedding_model,
        embedding_dim=cfg.embedding_dim,
        cache_ttl_seconds=cfg.cache_ttl_seconds,
    )
    limiter = rate_limiter or SlidingWindowRateLimiter(
        max_requests=cfg.rate_limit_max_requests,
        window_seconds=cfg.rate_limit_window_seconds,
    )

    fastapi_app = FastAPI(
        title="Master Project Chatbot API",
        version="1.0.0",
        description="Gemini-powered RAG chatbot for https://masterproject.c23434.net",
    )

    allow_all = "*" in cfg.allowed_origins
    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if allow_all else cfg.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    @fastapi_app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "model": cfg.gemini_model,
            "api_key_configured": bool(
                cfg.gemini_api_key and cfg.gemini_api_key != "your_gemini_api_key_here"
            ),
            "chunks_loaded": len(engine.kb.chunks),
            "embeddings_enabled": engine.kb.has_embeddings,
            "crawled_at": engine.kb.metadata.get("crawled_at"),
        }

    @fastapi_app.post("/api/chat", response_model=ChatResponse)
    def chat(payload: ChatRequest, request: Request) -> ChatResponse:
        client_ip = get_client_ip(request)
        allowed, retry_after = limiter.allow(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"Too many requests. Please wait {retry_after} seconds and try again.",
                headers={"Retry-After": str(retry_after)},
            )

        clean_message = payload.message.strip()
        if not clean_message:
            raise HTTPException(status_code=400, detail="Message cannot be empty.")

        history_dicts = [
            {"role": item.role, "content": item.content} for item in payload.history
        ]
        try:
            result = engine.answer(clean_message, history=history_dicts)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Gemini chat request failed")
            raise HTTPException(
                status_code=502,
                detail="Upstream Gemini API error. Please try again shortly.",
            ) from exc

        return ChatResponse(**result)

    # Local dev convenience routes (on Vercel, public/ files are served directly by Edge CDN)
    @fastapi_app.get("/", include_in_schema=False)
    def serve_demo_page() -> Response:
        demo_file = PUBLIC_DIR / "index.html"
        if not demo_file.exists():
            return JSONResponse({"detail": "Demo page not found"}, status_code=404)
        return FileResponse(demo_file, media_type="text/html")

    @fastapi_app.get("/widget.js", include_in_schema=False)
    def serve_widget_js() -> Response:
        widget_file = PUBLIC_DIR / "widget.js"
        if not widget_file.exists():
            return JSONResponse({"detail": "widget.js not found"}, status_code=404)
        return FileResponse(
            widget_file,
            media_type="application/javascript",
            headers={"Access-Control-Allow-Origin": "*"},
        )

    return fastapi_app


app = create_app()

"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_KB_PATH = BASE_DIR / "data" / "knowledge_base.json"


def _parse_origins(raw: str) -> list[str]:
    origins = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    return origins or ["*"]


@dataclass(frozen=True)
class Settings:
    """Immutable runtime configuration for the FastAPI chatbot."""

    gemini_api_key: str
    gemini_model: str
    gemini_embedding_model: str
    embedding_dim: int
    allowed_origins: list[str]
    rate_limit_max_requests: int
    rate_limit_window_seconds: int
    cache_ttl_seconds: int
    knowledge_base_path: Path


def load_settings() -> Settings:
    """Load settings from environment variables with safe defaults."""
    kb_override = os.getenv("KNOWLEDGE_BASE_PATH")
    kb_path = Path(kb_override) if kb_override else DEFAULT_KB_PATH

    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        gemini_embedding_model=os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").strip(),
        embedding_dim=int(os.getenv("EMBEDDING_DIM", "768")),
        allowed_origins=_parse_origins(
            os.getenv(
                "ALLOWED_ORIGINS",
                "https://masterproject.c23434.net,http://localhost:8000,http://127.0.0.1:8000",
            )
        ),
        rate_limit_max_requests=int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "20")),
        rate_limit_window_seconds=int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60")),
        cache_ttl_seconds=int(os.getenv("CACHE_TTL_SECONDS", "1800")),
        knowledge_base_path=kb_path,
    )

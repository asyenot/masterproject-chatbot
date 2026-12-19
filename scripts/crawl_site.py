"""Local crawler and indexer for https://masterproject.c23434.net/.

Fetches public HTML pages (plus linked PDF and DOCX documents on the same host),
extracts clean text, splits it into overlapping chunks, optionally computes Gemini
embeddings, and saves everything to api/data/knowledge_base.json for Vercel.

Usage:
    python scripts/crawl_site.py
    python scripts/crawl_site.py --url https://masterproject.c23434.net/ --max-pages 150
    python scripts/crawl_site.py --no-embed
    python scripts/crawl_site.py --skip-if-unchanged   # used by the scheduled GitHub Action

Embeddings of chunks whose text is unchanged since the last run are reused,
so only new or edited content is sent to the Gemini embedding API.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from dotenv import load_dotenv
import httpx

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - optional dependency
    PdfReader = None

try:
    from docx import Document as DocxDocument
except ImportError:  # pragma: no cover - optional dependency
    DocxDocument = None

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - optional dependency
    genai = None
    types = None


DEFAULT_START_URLS = [
    "https://masterproject.c23434.net/",
]
DEFAULT_OUTPUT_PATH = (
    Path(__file__).resolve().parent.parent / "api" / "data" / "knowledge_base.json"
)
SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
    ".css", ".js", ".map", ".woff", ".woff2", ".ttf", ".eot",
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".mp3", ".mp4", ".avi", ".mov", ".wmv",
    ".xlsx", ".xls", ".ppt", ".pptx",
}
SKIP_PATH_FRAGMENTS = (
    "/wp-admin",
    "/wp-login",
    "/wp-json",
    "/xmlrpc.php",
    "/feed",
    "/cart",
    "/checkout",
)
SKIP_QUERY_KEYS = ("replytocom=", "share=", "print=", "add-to-cart=")
DOC_EXTENSIONS = {".pdf", ".docx"}
MAX_DOC_BYTES = 15 * 1024 * 1024  # 15 MB safety cap per linked file


def normalize_url(url: str) -> str:
    """Strip fragments and normalize default index filenames/slashes."""
    parsed = urlparse(url)
    path = parsed.path or "/"
    # Collapse duplicate slashes
    path = re.sub(r"/{2,}", "/", path)
    # Deduplicate /index.html and /index.htm to directory path
    path = re.sub(r"/index\.html?$", "/", path, flags=re.I)
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", parsed.query, ""))


def is_allowed_html_url(url: str, allowed_host: str, base_path: str = "/") -> bool:
    """Return True if the URL is an HTML page within the target host and base path."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.netloc.lower() != allowed_host:
        return False
    lower_path = parsed.path.lower()
    if any(frag in lower_path for frag in SKIP_PATH_FRAGMENTS):
        return False
    lower_query = parsed.query.lower()
    if any(q in lower_query for q in SKIP_QUERY_KEYS):
        return False
    ext = Path(lower_path).suffix
    if ext in SKIP_EXTENSIONS or ext in DOC_EXTENSIONS:
        return False
    return parsed.path.startswith(base_path)


def is_allowed_doc_url(url: str, allowed_host: str) -> bool:
    """Return True if the URL is a PDF/DOCX hosted on the same domain."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.netloc.lower() != allowed_host:
        return False
    return Path(parsed.path.lower()).suffix in DOC_EXTENSIONS


def extract_html_content(html: str, url: str) -> tuple[str, str, list[str]]:
    """Extract clean page title, body text, and discovered links from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()

    links: list[str] = []
    for tag in soup.find_all("a", href=True):
        href = tag["href"].strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        links.append(normalize_url(urljoin(url, href)))

    # Remove non-content elements and navigation/footer boilerplate before reading text
    for noise in soup(["script", "style", "noscript", "svg", "iframe", "nav", "footer"]):
        noise.decompose()

    body = soup.body or soup
    main_candidate = soup.find("main") or soup.find("article")

    def _clean_text(node: Any) -> str:
        raw = node.get_text(separator="\n")
        lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)

    body_text = _clean_text(body)
    text = body_text
    if main_candidate is not None:
        candidate_text = _clean_text(main_candidate)
        # Only narrow to <main>/<article> if it actually holds the bulk of the page
        if len(candidate_text) >= 200 and len(candidate_text) >= len(body_text) * 0.4:
            text = candidate_text

    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(strip=True) if h1 else url

    return title, text, links


def extract_pdf_text(content: bytes) -> str:
    """Extract text from a PDF byte stream if pypdf is available."""
    if PdfReader is None:
        return ""
    reader = PdfReader(io.BytesIO(content))
    pages = []
    for page in reader.pages:
        extracted = (page.extract_text() or "").strip()
        if extracted:
            pages.append(extracted)
    return "\n\n".join(pages)


def extract_docx_text(content: bytes) -> str:
    """Extract paragraph and table text from a DOCX byte stream if python-docx is available."""
    if DocxDocument is None:
        return ""
    doc = DocxDocument(io.BytesIO(content))
    parts = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def chunk_text(text: str, chunk_size: int = 900, overlap: int = 150) -> list[str]:
    """Split text into overlapping chunks without breaking mid-word when avoidable."""
    cleaned = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    text_len = len(cleaned)
    while start < text_len:
        end = min(start + chunk_size, text_len)
        if end < text_len:
            # Prefer breaking on a newline or space near the end of the window
            break_pos = cleaned.rfind("\n", start + chunk_size // 2, end)
            if break_pos == -1:
                break_pos = cleaned.rfind(" ", start + chunk_size // 2, end)
            if break_pos > start:
                end = break_pos
        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= text_len:
            break
        start = max(end - overlap, start + 1)
    return chunks


def normalize_vector(vec: list[float]) -> list[float]:
    """Normalize an embedding vector to unit L2 length and round for compact JSON."""
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return [0.0 for _ in vec]
    return [round(v / norm, 6) for v in vec]


def embed_chunks(
    chunks: list[dict[str, Any]],
    api_key: str,
    model: str,
    dim: int,
    batch_size: int = 50,
    max_retries: int = 6,
) -> bool:
    """Compute normalized Gemini embeddings in-place on chunk dicts, retrying on 429 limits."""
    if genai is None or types is None:
        print("[warn] google-genai is not installed; skipping embeddings.")
        return False

    client = genai.Client(api_key=api_key)
    total = len(chunks)
    for start in range(0, total, batch_size):
        batch = chunks[start : start + batch_size]
        texts = [f"{item['title']}\n{item['text']}" for item in batch]

        response = None
        for attempt in range(max_retries):
            try:
                response = client.models.embed_content(
                    model=model,
                    contents=texts,
                    config=types.EmbedContentConfig(output_dimensionality=dim),
                )
                break
            except Exception as exc:
                err_str = str(exc)
                if ("429" in err_str or "RESOURCE_EXHAUSTED" in err_str) and attempt < max_retries - 1:
                    wait_seconds = 62
                    match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str, flags=re.I)
                    if match:
                        wait_seconds = max(5, int(float(match.group(1))) + 3)
                    print(
                        f"[embed] Rate limit hit at chunk {start + 1}/{total}; "
                        f"waiting {wait_seconds}s before retry..."
                    )
                    time.sleep(wait_seconds)
                    continue
                raise

        if response is None:
            raise RuntimeError("Failed to generate embeddings after retries.")

        for item, emb in zip(batch, response.embeddings):
            item["embedding"] = normalize_vector(list(emb.values))
        print(f"[embed] Embedded {min(start + batch_size, total)}/{total} chunks")
    return True


def discover_sitemap_urls(client: httpx.Client, origin: str, max_sitemaps: int = 10) -> list[str]:
    """Fetch URLs from sitemap.xml or wp-sitemap.xml if available."""
    found_urls: list[str] = []
    sitemap_queue: deque[str] = deque([f"{origin}/sitemap.xml", f"{origin}/wp-sitemap.xml"])
    seen_sitemaps: set[str] = set()

    while sitemap_queue and len(seen_sitemaps) < max_sitemaps:
        sm_url = sitemap_queue.popleft()
        if sm_url in seen_sitemaps:
            continue
        seen_sitemaps.add(sm_url)
        try:
            resp = client.get(sm_url)
            if resp.status_code != 200 or "<loc>" not in resp.text:
                continue
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", resp.text, flags=re.I)
            for loc in locs:
                clean_loc = normalize_url(loc)
                if clean_loc.lower().endswith(".xml") and clean_loc not in seen_sitemaps:
                    sitemap_queue.append(clean_loc)
                else:
                    found_urls.append(clean_loc)
        except Exception:
            continue

    return found_urls


def crawl_site(
    start_urls: list[str] | str,
    max_pages: int = 300,
    delay_seconds: float = 0.2,
    include_docs: bool = True,
    path_only: bool = False,
) -> list[dict[str, Any]]:
    """Crawl HTML pages and optional linked PDF/DOCX documents across the target domain."""
    seed_list = [start_urls] if isinstance(start_urls, str) else list(start_urls)
    normalized_seeds = [normalize_url(u) for u in seed_list if u.strip()]
    parsed_primary = urlparse(normalized_seeds[0])
    allowed_host = parsed_primary.netloc.lower()
    origin = f"{parsed_primary.scheme}://{allowed_host}"

    if path_only:
        base_path = (
            parsed_primary.path
            if parsed_primary.path.endswith("/")
            else parsed_primary.path + "/"
        )
    else:
        base_path = "/"

    queue: deque[str] = deque(normalized_seeds)
    queued_set: set[str] = set(normalized_seeds)
    visited: set[str] = set()
    doc_urls: set[str] = set()
    documents: list[dict[str, Any]] = []

    headers = {
        "User-Agent": "MasterProjectChatbotCrawler/1.0 (+https://masterproject.c23434.net/)"
    }

    with httpx.Client(timeout=20.0, follow_redirects=True, headers=headers) as client:
        for sm_url in discover_sitemap_urls(client, origin):
            if sm_url not in queued_set:
                if is_allowed_html_url(sm_url, allowed_host, base_path):
                    queue.append(sm_url)
                    queued_set.add(sm_url)
                elif include_docs and is_allowed_doc_url(sm_url, allowed_host):
                    doc_urls.add(sm_url)

        while queue and len(visited) < max_pages:
            url = queue.popleft()
            if url in visited:
                continue
            visited.add(url)

            try:
                resp = client.get(url)
                resp.raise_for_status()
            except Exception as exc:
                print(f"[skip] {url} -> {exc}")
                continue

            content_type = resp.headers.get("content-type", "").lower()
            if "text/html" not in content_type:
                continue

            final_url = normalize_url(str(resp.url))
            title, text, links = extract_html_content(resp.text, final_url)
            if text:
                documents.append(
                    {
                        "url": final_url,
                        "title": title,
                        "doc_type": "html",
                        "text": text,
                    }
                )
                print(f"[page {len(documents)}] {title} ({final_url}, {len(text)} chars)")

            for link in links:
                if link in visited or link in queued_set:
                    continue
                if is_allowed_html_url(link, allowed_host, base_path):
                    queue.append(link)
                    queued_set.add(link)
                elif include_docs and is_allowed_doc_url(link, allowed_host):
                    doc_urls.add(link)

            if delay_seconds > 0:
                time.sleep(delay_seconds)

        if include_docs and doc_urls:
            print(f"[docs] Found {len(doc_urls)} linked PDF/DOCX files; extracting...")
            for doc_url in sorted(doc_urls):
                try:
                    resp = client.get(doc_url)
                    resp.raise_for_status()
                    if len(resp.content) > MAX_DOC_BYTES:
                        print(f"[skip doc >15MB] {doc_url}")
                        continue
                    ext = Path(urlparse(doc_url).path.lower()).suffix
                    if ext == ".pdf":
                        doc_text = extract_pdf_text(resp.content)
                    else:
                        doc_text = extract_docx_text(resp.content)
                    if doc_text.strip():
                        filename = Path(urlparse(doc_url).path).name or doc_url
                        documents.append(
                            {
                                "url": doc_url,
                                "title": filename,
                                "doc_type": ext.lstrip("."),
                                "text": doc_text.strip(),
                            }
                        )
                        print(f"[doc] {filename} ({len(doc_text)} chars)")
                except Exception as exc:
                    print(f"[skip doc] {doc_url} -> {exc}")

    return documents


def _chunk_key(item: dict[str, Any]) -> tuple[str, str, str, str]:
    return (item["url"], item["title"], item.get("doc_type", ""), item["text"])


def content_fingerprint(chunks: list[dict[str, Any]]) -> str:
    """Order-independent hash of chunk contents, used to detect website changes."""
    digest = hashlib.sha256()
    for key in sorted(_chunk_key(item) for item in chunks):
        digest.update("\x1f".join(key).encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()


def load_previous_kb(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def reuse_embeddings(
    chunks: list[dict[str, Any]],
    previous: dict[str, Any] | None,
    embedding_model: str,
    embedding_dim: int,
) -> int:
    """Copy embeddings from the previous knowledge base onto unchanged chunks."""
    if not previous:
        return 0
    meta = previous.get("metadata", {})
    if meta.get("embedding_model") != embedding_model or meta.get("embedding_dim") != embedding_dim:
        return 0
    known = {
        _chunk_key(item): item["embedding"]
        for item in previous.get("chunks", [])
        if item.get("embedding")
    }
    reused = 0
    for item in chunks:
        emb = known.get(_chunk_key(item))
        if emb:
            item["embedding"] = emb
            reused += 1
    return reused


def build_knowledge_base(
    documents: list[dict[str, Any]],
    base_url: str,
    api_key: str | None,
    embedding_model: str,
    embedding_dim: int,
    compute_embeddings: bool,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Chunk crawled documents and build the serializable knowledge_base payload."""
    chunks: list[dict[str, Any]] = []
    for doc_idx, doc in enumerate(documents):
        for chunk_idx, piece in enumerate(chunk_text(doc["text"])):
            chunks.append(
                {
                    "id": f"doc{doc_idx}_chunk{chunk_idx}",
                    "url": doc["url"],
                    "title": doc["title"],
                    "doc_type": doc["doc_type"],
                    "text": piece,
                }
            )

    has_embeddings = False
    if compute_embeddings and chunks:
        if api_key and api_key != "your_gemini_api_key_here":
            reused = reuse_embeddings(chunks, previous, embedding_model, embedding_dim)
            missing = [item for item in chunks if not item.get("embedding")]
            print(f"[embed] Reusing {reused} unchanged embeddings; {len(missing)} chunks to embed")
            has_embeddings = True
            if missing:
                has_embeddings = embed_chunks(
                    missing, api_key=api_key, model=embedding_model, dim=embedding_dim
                )
        else:
            print(
                "[warn] GEMINI_API_KEY is missing; saving text chunks without embeddings. "
                "The backend will use keyword retrieval until re-indexed with an API key."
            )

    return {
        "metadata": {
            "base_url": base_url,
            "crawled_at": datetime.now(timezone.utc).isoformat(),
            "embedding_model": embedding_model if has_embeddings else None,
            "embedding_dim": embedding_dim if has_embeddings else 0,
            "page_count": len(documents),
            "chunk_count": len(chunks),
            "content_hash": content_fingerprint(chunks),
        },
        "chunks": chunks,
    }


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Crawl and index masterproject website.")
    parser.add_argument(
        "--url",
        nargs="+",
        default=DEFAULT_START_URLS,
        help="One or more starting seed URLs (crawls entire domain by default)",
    )
    parser.add_argument("--max-pages", type=int, default=300, help="Maximum HTML pages to crawl")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_PATH), help="Output JSON path")
    parser.add_argument(
        "--path-only",
        action="store_true",
        help="Restrict crawl strictly under the first URL path instead of the full domain",
    )
    parser.add_argument("--no-docs", action="store_true", help="Skip linked PDF/DOCX extraction")
    parser.add_argument("--no-embed", action="store_true", help="Skip Gemini embedding generation")
    parser.add_argument(
        "--skip-if-unchanged",
        action="store_true",
        help="Leave the knowledge base untouched when the crawled content has not changed",
    )
    parser.add_argument(
        "--min-ratio",
        type=float,
        default=0.5,
        help="Refuse to save if the new crawl has fewer than this share of the previous chunks "
        "(protects against a half-failed crawl while the site is down); 0 disables",
    )
    args = parser.parse_args()
    output_path = Path(args.output)
    previous = load_previous_kb(output_path)

    documents = crawl_site(
        start_urls=args.url,
        max_pages=args.max_pages,
        include_docs=not args.no_docs,
        path_only=args.path_only,
    )
    if not documents:
        print("[error] No documents were extracted. Check network access or target URL.")
        raise SystemExit(1)

    embedding_model = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
    embedding_dim = int(os.getenv("EMBEDDING_DIM", "768"))
    api_key = os.getenv("GEMINI_API_KEY")

    parsed_primary = urlparse(args.url[0])
    metadata_base_url = (
        args.url[0]
        if args.path_only
        else f"{parsed_primary.scheme}://{parsed_primary.netloc}/"
    )

    if previous is not None:
        new_chunks = [
            {"url": d["url"], "title": d["title"], "doc_type": d["doc_type"], "text": piece}
            for d in documents
            for piece in chunk_text(d["text"])
        ]
        old_chunks = previous.get("chunks", [])
        if args.skip_if_unchanged and content_fingerprint(new_chunks) == content_fingerprint(old_chunks):
            print("[unchanged] Website content is the same as the saved knowledge base; nothing to do.")
            return
        if args.min_ratio > 0 and len(new_chunks) < args.min_ratio * len(old_chunks):
            print(
                f"[error] New crawl has only {len(new_chunks)} chunks vs {len(old_chunks)} before; "
                "the site may be partly down. Not saving (use --min-ratio 0 to override)."
            )
            raise SystemExit(1)

    kb = build_knowledge_base(
        documents=documents,
        base_url=metadata_base_url,
        api_key=api_key,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        compute_embeddings=not args.no_embed,
        previous=previous,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(kb, ensure_ascii=False), encoding="utf-8")
    size_kb = output_path.stat().st_size / 1024
    print(
        f"[done] Wrote {kb['metadata']['chunk_count']} chunks from "
        f"{kb['metadata']['page_count']} documents to {output_path} ({size_kb:.1f} KB)"
    )


if __name__ == "__main__":
    main()

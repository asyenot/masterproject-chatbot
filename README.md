# FKM Master Project Chatbot (FastAPI + Gemini API + Vercel)

Embeddable Gemini-powered Q&A chatbot for **https://masterproject.c23434.net/** (Master Project portal, Faculty of Mechanical Engineering, UTM) designed to be built and hosted **completely separately** from the main website repository and embedded with a single `<script>` tag.

## Architecture (Built for ~700 Students on Vercel)

- **`public/widget.js`** — Self-contained floating chat widget rendered inside a Shadow DOM (CSS isolated from the host site). Served directly from Vercel's static Edge CDN so 700 users loading the widget do not trigger Python cold starts.
- **`scripts/crawl_site.py`** — Local crawler that scrapes **all public HTML pages across the entire `masterproject.c23434.net` domain** (e.g. `/start/`, `/assessment/`, `/logbook/`, `/template/`, etc.) plus sitemap URLs and linked `.pdf`/`.docx` files, chunks them, and computes normalized Gemini embeddings into `api/data/knowledge_base.json`.
- **`api/index.py`** — Lightweight Python FastAPI serverless backend (`/api/chat`, `/api/health`) with:
  - Hybrid semantic + keyword retrieval in pure Python (no heavy `torch`/`numpy` bundles, fast Vercel deploys & cold starts).
  - In-memory TTL answer cache for repeated FAQ questions.
  - Per-IP sliding-window rate limiting to protect your Gemini API quota.
  - CORS restricted to configured origins (`https://masterproject.c23434.net` + your preview/local URLs).

---

## Step 1: Local Setup & Crawling the Website

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1

pip install -r requirements.txt -r requirements-crawl.txt
copy .env.example .env
```

Edit `.env` and set your `GEMINI_API_KEY` from Google AI Studio.

Then crawl and index the website into `api/data/knowledge_base.json`:

```bash
python scripts/crawl_site.py
```

> The GitHub Action in `.github/workflows/refresh-knowledge-base.yml` re-crawls the site every day at 02:00 Malaysia time. When pages or documents change, it re-embeds only the changed text and commits the new knowledge base, and Vercel redeploys. To set it up, add a `GEMINI_API_KEY` repository secret on GitHub (**Settings → Secrets and variables → Actions**). To refresh right away, open **Actions → Refresh knowledge base → Run workflow**, or run `python scripts/crawl_site.py` locally and push.

---

## Step 2: Run & Test Locally

```bash
uvicorn api.index:app --reload --port 8000
```

Open `http://localhost:8000` to view the health status, test the floating chat widget, and copy the embed tag.

Run automated tests:

```bash
python -m unittest discover -s tests -v
```

---

## Step 3: Deploy to Vercel

1. Push this project to a GitHub/GitLab/Bitbucket repository (make sure `api/data/knowledge_base.json` **is committed** after running `crawl_site.py`, and `.env` is **not** committed).
2. Import the repository in **Vercel** (Framework Preset: *FastAPI*; `pyproject.toml` points Vercel at `api.index:app`).
3. In Vercel **Project Settings → Environment Variables**, add:
   - `GEMINI_API_KEY` = your Gemini API key
   - `ALLOWED_ORIGINS` = `https://masterproject.c23434.net,https://YOUR-PROJECT.vercel.app`
   - Optional: `GEMINI_MODEL` (`gemini-3.5-flash-lite`), `RATE_LIMIT_MAX_REQUESTS` (`20`), `CACHE_TTL_SECONDS` (`1800`)
4. Deploy.

---

## Step 4: Embed Into Your Supervisor's Website (1 Line — No Code Shared)

Your supervisor does **not** need any of your Python/FastAPI source code or repository, and you do **not** need their website repository. Your Vercel deployment hosts both `widget.js` and `/api/chat`.

Your supervisor only pastes this single line into their website layout/footer (before `</body>`):

```html
<script src="https://YOUR-PROJECT.vercel.app/widget.js" defer></script>
```

Optional attributes on `<script>`:
- `data-title="Master Project Assistant"`
- `data-subtitle="FKM UTM"`
- `data-greeting="Hi! Ask me anything about the Master Project."`

---

## Important Notes for 700 Student Users

- **Gemini API Quota:** The Gemini API free tier has strict requests-per-minute limits. For 700 active students (especially around submission deadlines), enable billing / Tier 1 on your Google AI Studio API key so requests are not throttled (`429`).
- **Vercel Limits:** Vercel's static CDN handles `widget.js` effortlessly, while `/api/chat` runs as a serverless Python function. Keeping `CACHE_TTL_SECONDS=1800` helps absorb spikes when many students ask the same questions.
- **Public vs. Login-Gated Content:** The crawler indexes all public pages, PDFs, and DOCX templates. It cannot access private logged-in pages (such as individual e-logbooks).

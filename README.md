# HackSearch — Hackathons, Contests & Career Opportunities for Builders

A 100% static, mobile-first opportunity radar for software engineering and computing students across **Nigeria, Africa, and Global/Online**. Powered by Python 3.11+, a persistent `data/events.json` store, Jinja2 templates, and scheduled **GitHub Actions** deploying directly to **GitHub Pages**.

See [docs/ROADMAP.md](docs/ROADMAP.md) for the v3 product roadmap (career engine + Expo mobile app) and [docs/SDLC.md](docs/SDLC.md) for the v2.0 Requirements & SDLC Specification.

---

## Architecture & Repository Layout

```text
.
├── .github/
│   ├── ISSUE_TEMPLATE/
│   │   └── submit-event.yml      # Community event submission Issue Form
│   └── workflows/
│       ├── ci.yml                # Ruff lint + offline pytest (>80% cov) + <200 KB bundle check
│       ├── discover.yml          # Twice-weekly (Mon/Thu) discovery + Pages deploy
│       ├── daily-refresh.yml     # Daily zero-API-key status refresh + Pages deploy
│       └── ingest-submission.yml # Auto-ingests community issues labeled `approved`
├── data/
│   └── events.json           # Persistent single source of truth
├── docs/
│   └── SDLC.md               # v2.0 Requirements & SDLC Plan
├── src/
│   ├── main.py               # CLI entrypoint (--discover, --refresh, --dry-run)
│   ├── config.py             # Environment settings
│   ├── models.py             # Canonical Event dataclass & category/status enums
│   ├── pipeline/             # dates.py, rules.py, normalize.py, untrusted.py, enrich.py, verify.py
│   ├── sources/              # base.py protocol + search.py (DDGS / Tavily)
│   ├── store/                # repository.py (atomic load/merge/refresh/save)
│   └── render/               # site.py (Jinja2 pre-rendered HTML) & feeds.py (RSS + .ics)
├── templates/
│   ├── index.html            # Pre-rendered Brutalist editorial Jinja2 template
│   ├── styles.css            # Mobile-responsive stylesheet
│   └── app.js                # Progressive client-side search, filters & bookmarks
├── tests/                    # Offline fixture-backed pytest suite
└── pyproject.toml
```

---

## Local Setup & Commands

```powershell
# 1. Activate virtual environment & install dependencies (with dev tools)
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 2. Configure environment variables (only needed for --discover)
cp .env.example .env
# Add GEMINI_API_KEY to .env
```

### Daily Offline Status Refresh & Build (No API Keys Needed)
```bash
python -m src.main --refresh --dist dist
# Or preview without writing data/events.json:
python -m src.main --refresh --dry-run --dist dist
```

### Full Discovery Run
```bash
python -m src.main --discover --dry-run --dist dist
python -m src.main --discover --dist dist
```

### Lint & Unit Tests
```bash
ruff check src tests tracker.py
pytest --cov=src --cov-report=term-missing
```

---

## GitHub Pages Deployment

1. Add `GEMINI_API_KEY` (and optional `TAVILY_API_KEY`) under **Settings → Secrets and variables → Actions**.
2. Go to **Settings → Pages → Build and deployment** and set **Source** to **GitHub Actions**.
3. Trigger **Discover Events & Deploy Pages** (or **Daily Status Refresh & Deploy Pages**) from the **Actions** tab.
   - Only `data/events.json` is committed back to `main`; `dist/` (`index.html`, `styles.css`, `app.js`, `feed.xml`, `calendar.ics`) is published directly as a Pages artifact.

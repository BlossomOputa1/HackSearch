# HackSearch v2.0 — Requirements Analysis & SDLC Specification

**Author:** Blossom Chidera
**Architecture:** 100% Static Web Platform (`dist/` → GitHub Pages via GitHub Actions) + Persistent JSON Store (`data/events.json`)
**Status:** Locked In (December 2026)

---

## 1. Overview & Scope

HackSearch is an automated, always-current opportunity radar where software engineering and computing students in Nigeria, across Africa, and globally online can discover active **hackathons**, **coding & CTF competitions**, **esports tournaments**, and **startup pitch events / demo days** before registration closes.

### In Scope
- **Structured-first discovery** (Phase 2: CTFtime API, Devpost, MLH, Codeforces API, Zindi, VC4A / Opportunity Desk for Startup Pitches, Challengermode for Esports, plus opt-in Kaggle & curated Luma calendars) with **DuckDuckGo / Tavily** web search as a secondary long-tail fallback.
- **Gemini structured enrichment & live verification** strictly for unstructured pages, with prompt-injection hygiene on all third-party text.
- **Deterministic code-level filtering (`src/pipeline/rules.py`)** enforcing HTTPS-only URLs, geography rules (`global`/`online` + `nigeria`/`africa` in-person), and anti-conference/expo guards.
- **Persistent event store (`data/events.json`)** retaining `first_seen` and `last_verified` across runs so weak discovery runs never wipe active listings.
- **Two-tier GitHub Actions schedule:** twice-weekly `--discover` + daily zero-API-key `--refresh` rebuilding `dist/` and deploying via `actions/deploy-pages@v4` (committing only `data/events.json` to `main`).
- **Pre-rendered Jinja2 static site (`templates/` → `dist/`)** with progressive client-side search/filtering (`app.js`), mobile-first responsive Brutalist editorial design, `feed.xml` (RSS 2.0), and `calendar.ics` (RFC 5545).
- **Community submissions** via GitHub Issue form with maintainer `approved`-label auto-ingest workflow, plus **single deduplicated `[pipeline-health]` issue** alerting.

### Out of Scope (v2.0)
> **Superseded for v3:** opportunity-scope expansion, Supabase-backed accounts, notifications, and Expo native mobile apps are now planned. See [ROADMAP.md](ROADMAP.md).
- Messaging bots (Telegram, WhatsApp), email newsletters, user accounts/authentication, subscriber databases, team formation, payments, native mobile apps, and FR-11 (past winners archive links — deferred to v2.1+).

---

## 2. Functional Requirements (Locked MoSCoW)

| ID | Priority | Requirement |
| --- | --- | --- |
| **FR-1** | Must | Persist every verified event's full record in `data/events.json` (`first_seen`, `last_verified`, dates, metadata) and retain active events across runs. |
| **FR-2** | Must | Run a twice-weekly `--discover` workflow and a daily lightweight `--refresh` workflow (`open`, `closing_soon`, `ongoing`, `expired`) deploying `dist/` to GitHub Pages. |
| **FR-3** | Must | Ingest from structured sources first (CTFtime, Devpost, MLH, Codeforces, Zindi, VC4A/Opportunity Desk, Challengermode; opt-in Kaggle/Luma) with DDGS/Tavily as fallback. |
| **FR-4** | Must | Enforce geography and event-type rules in deterministic Python (`rules.py`): allow global/online + Africa/Nigeria in-person; reject non-competitive conferences, expos, summits, and non-HTTPS URLs. |
| **FR-5** | Must | Display rich event cards: title, category, format, location/region, nullable `prize_pool`, `team_size`, `cost`, `eligibility`, deadline countdown, source label, `last_verified`, and direct apply link. |
| **FR-6** | Must | Alert maintainers on failed runs, zero-result regressions, or broken sources via a single deduplicated `[pipeline-health]` GitHub Issue (auto-updated/reopened, auto-closed on recovery). |
| **FR-7** | Should | Pre-render `<article class="card">` elements in Jinja2 HTML and progressively enhance instant client-side search, category tabs, quick chips, view toggles, and `localStorage` bookmarks in `app.js`. |
| **FR-8** | Should | Generate `dist/feed.xml` (RSS 2.0) and `dist/calendar.ics` (iCalendar) on every build. |
| **FR-9** | Should | Provide `.github/ISSUE_TEMPLATE/submit-event.yml` + an `approved`-label GitHub Action that validates submissions through `rules.py` and merges them into `data/events.json`. |
| **FR-10** | Could | Attach deterministic tags (`ai`, `web3`, `cybersecurity`, `data-science`, `student-only`, `beginner-friendly`, `has-prize`) from explicit source fields/keywords only. |

---

## 3. Non-Functional Requirements

- **Accuracy:** >=95% of listed events are open and in scope; no expired event remains active >24h past its deadline.
- **Reliability:** Fault-isolated sources; failed runs never overwrite last known good `data/events.json` or live Pages deployment.
- **Performance & Accessibility:** <2s load on slow 3G; initial payload <200 KB (excluding fonts); usable down to `320px–360px` mobile screens; full event list readable with JavaScript disabled.
- **Security & Privacy:** Zero secrets in git; HTTPS-only fetches (including post-redirect checks); scraped text sanitized via `src/pipeline/untrusted.py` and grounded against input URLs; zero PII stored.
- **Maintainability:** Every Python module `<400` lines; HTML/CSS/JS separated into `templates/`; `ruff` lint + offline `pytest --cov` (>=80% on dates, normalization, store, and rules) enforced on PRs.

---

## 4. Canonical `data/events.json` Record Schema

```json
{
  "id": "https://example.devpost.com",
  "name": "Global AI Hackathon 2026",
  "url": "https://example.devpost.com",
  "category": "hackathon",
  "format": "online",
  "location": "Global (Online)",
  "region": "global",
  "start_date": "2026-12-10",
  "end_date": "2026-12-18",
  "deadline": "2026-12-15",
  "status": "open",
  "summary": "Build open-source AI agents competing for cash prizes.",
  "prize_pool": "$10,000",
  "cost": "Free",
  "eligibility": "Open to students and developers worldwide",
  "team_size": "1-4",
  "tags": ["ai", "beginner-friendly", "has-prize"],
  "source": "devpost",
  "first_seen": "2026-12-03",
  "last_verified": "2026-12-03"
}
```

---

## 5. Phased Roadmap

1. **Phase 0 — Foundation:** Modular `src/` (`<400` LOC/file), Jinja2 `templates/` (`index.html`, `styles.css`, `app.js`) + `feed.xml` / `calendar.ics`, persistent `data/events.json`, `--discover` / `--refresh` / `--dry-run` CLI, `ci.yml` (`ruff` + `pytest --cov`), and Actions Pages deployment workflow.
2. **Phase 1 — Trust the Data:** Expanded edge-case coverage in `rules.py` & `dates.py`, GitHub Actions job summary rejection-reason reporting, and deduplicated `[pipeline-health]` issue alerting.
3. **Phase 2 — Structured Discovery & Rich Cards:** Source adapters (`ctftime.py`, `devpost.py`, `mlh.py`, `codeforces.py`, `zindi.py`, pitch & esports feeds, opt-in `kaggle.py` / `luma.py`) feeding normalized rich fields.
4. **Phase 3 — Web Experience & Community:** Tag filter UI refinements, Lighthouse CI checks, and `submit-event.yml` + `approved`-label ingestion workflow.

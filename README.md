# Weekly Tech, Gaming & Startup Event Radar

A free, automated Python 3.11+ tracker that runs every **Monday at 07:00 UTC (08:00 WAT)** via GitHub Actions to discover upcoming and ongoing opportunities and automatically publish an interactive **`index.html`** dashboard on **GitHub Pages**.

No email passwords, WhatsApp bots, or Telegram tokens required — only a free `GEMINI_API_KEY`.

## What It Tracks

| Category | Scope |
| --- | --- |
| **Hackathons** | Software, AI, Hardware, Web3 (Devpost, DoraHacks, MLH, regional hackathons) |
| **Coding & Computer Competitions** | Competitive programming, CTF cybersecurity, Kaggle / Zindi data science |
| **Gaming & Esports Tournaments** | Global online & African/Nigerian esports tournaments |
| **Startup Pitching Events & Demo Days** | Global & African/Nigerian pitch competitions and accelerator demo days |

**Geography Priority:** Online/global events open to international participants, plus in-person and regional events across **Nigeria and Africa**.

**Dashboard Features (`index.html`):**
- Live keyword search across event titles, locations, and descriptions
- Category filter tabs with live counts
- Quick filter chips: **New This Week**, **Closing Soon**, **Nigeria & Africa**, **Online**, and **Saved (★)**
- Local browser bookmarks (`localStorage`) + Dark/Light mode toggle
- Automatic expiry filtering and `[NEW]` vs `[STILL OPEN]` badges via `seen_events.json`

---

## Repository Structure

```text
.
├── .github/
│   └── workflows/
│       └── weekly_events.yml   # Scheduled Monday 07:00 UTC + manual workflow_dispatch
├── .env.example                # Environment variable template for local testing
├── .gitignore
├── index.html                  # Auto-generated interactive dashboard (served by GitHub Pages)
├── README.md
├── requirements.txt
├── seen_events.json            # Lightweight URL history committed by GitHub Actions
└── tracker.py                  # Main modular script
```

---

## Step 1: Get a Free Gemini API Key

1. Open [Google AI Studio](https://aistudio.google.com/apikey).
2. Click **Create API key** and copy it as `GEMINI_API_KEY`.

*(Optional)* If you want a backup search provider in case DuckDuckGo rate-limits, you can also grab a free tier key (1,000 searches/month) at [app.tavily.com](https://app.tavily.com/) and set `TAVILY_API_KEY`.

---

## Step 2: Local Setup & Testing

```bash
# 1. Create and activate a Python 3.11+ virtual environment
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env
# Add your GEMINI_API_KEY to .env
```

### Dry-Run Preview (does not overwrite `index.html` or `seen_events.json`)
```bash
python tracker.py --dry-run --save-preview preview.html
```
Open `preview.html` in your browser to inspect the interactive dashboard.

### Live Local Update (writes `index.html` and `seen_events.json`)
```bash
python tracker.py
```

---

## Step 3: Publish Live on GitHub Pages (100% Free)

1. Push this repository to GitHub.
2. Add your secret:
   - Go to **Settings → Secrets and variables → Actions → New repository secret**.
   - Add `GEMINI_API_KEY` (and optionally `TAVILY_API_KEY`).
3. Enable workflow write permissions so GitHub Actions can commit `index.html` and `seen_events.json`:
   - Go to **Settings → Actions → General → Workflow permissions** → select **Read and write permissions** → **Save**.
4. Enable **GitHub Pages**:
   - Go to **Settings → Pages**.
   - Under **Build and deployment**, set **Source** to **Deploy from a branch**.
   - Select branch **`main`** and folder **`/ (root)`**, then click **Save**.
5. **Run it once now:**
   - Open the **Actions** tab → **Weekly Event Tracker** → **Run workflow** (`dry_run = false`).
   - Within ~1 minute of completion, your live dashboard will be available at:
     `https://<your-username>.github.io/<your-repo>/`
   - From then on, it updates automatically every **Monday at 07:00 UTC (08:00 WAT)**.

---

## Customization

- **Schedule:** Edit the `cron` expression in `.github/workflows/weekly_events.yml` (default `"0 7 * * 1"`).
- **Search Queries:** Edit `build_search_queries()` in `tracker.py` to add niche stacks, specific games, or cities.
- **Event Volume:** Adjust `MAX_EVENTS_PER_CATEGORY` (default `8`) and `MAX_RESULTS_PER_QUERY` (default `8`).

# HackSearch Product Roadmap (v3)

**Vision:** HackSearch is the career engine for builders. It helps early-career developers, especially in Nigeria and across Africa, **discover** the right opportunities, **decide** which are worth their time, **commit** and follow through, and **capture** the results as career capital they can show.

**North-star metric:** opportunities a user *applied to* per month. Supporting metrics: weekly returning users, saves that turn into applications, and push opt-in rate.

_Last updated: 6 Dec 2026. Owner: Blossom Chidera._

---

## Locked decisions

| # | Decision | Outcome |
|---|---|---|
| D1 | Opportunity scope | **Expand** beyond competitions to open-source programs, fellowships, accelerators, grants and bounties, plus *funded* conference scholarships. |
| D2 | Backend | **Supabase** is added when accounts are needed (tracker, profiles, synced saves). The public site and data stay static on Pages/CDN. |
| D3 | Mobile stack | **Expo** (React Native + TypeScript), built and shipped with EAS Build and Submit, with over-the-air updates. |
| D4 | Domain | A custom domain (e.g. `hacksearch.dev`) **before the app store launch**, so Universal Links and App Links work. Stay on `github.io` until then. |
| D5 | Brand | The product name is **HackSearch** everywhere, set as a serif-italic wordmark with a hover/tap animation. |

These decisions replace the "Out of Scope (v2.0)" list in [SDLC.md](SDLC.md) for native mobile apps, user accounts and notifications.

---

## Phase 1: Trust and foundation *(Sprints 1–2)*

- [x] **B1** Stop forcing Devpost "game" search results into `esports` (`sources/challengermode.py`)
- [x] **B2** Keep "closing soon" strictly for deadlines/end dates ≤ 7 days away (Python and `app.js`); separate `starting_soon` badge optional
- [x] **B3** Reject calls for judges, mentors and volunteers in `rules.py`
- [x] **B4** Persist per-source `last_fetched`/`last_kept`/`last_run` counts in `source_health` (alerting on repeated zeros already wired)
- [x] **B6** Publish a versioned public API: `dist/api/v1/events.json` (+ `meta.json`)
- [ ] **B7** Pre-render a page per event at `dist/e/<slug>/` with OpenGraph and Twitter cards
- [ ] Privacy-friendly analytics (GoatCounter or Plausible)
- [ ] Brand rename and animated wordmark ✅

## Phase 2: Coverage and new opportunity types *(Sprints 2–3)*

- [ ] Add an `opportunity_type` field: `competition | oss-program | fellowship | accelerator | grant | scholarship`
- [ ] New categories in `models.py`: `open-source`, `fellowship`, `grant`
- [ ] Sources: Devfolio, DoraHacks, ETHGlobal, Unstop, HackerEarth, Lablab.ai, Kaggle (on by default), AtCoder, LeetCode contests, picoCTF / HTB
- [ ] Curated YAML for programs that run every year: GSoC, Outreachy, LFX Mentorship, MLH Fellowship, Hacktoberfest, ALX, Google for Startups Africa, YC, Gitcoin, Superteam
- [ ] Fix the zero-yield sources: MLH, CTFtime, Opportunity Desk, Challengermode
- [ ] Target: **150+ active listings**, no single source above 30%

## Phase 3: Decision support and retention on the web *(Sprints 3–4)*

- [ ] Eligibility fields: `payout_regions`, `visa_required`, `age_min`, `student_required`
- [ ] "Can I join from Nigeria?" badge
- [ ] `effort` (hours), `difficulty`, `sponsor_hiring` and a legitimacy score
- [ ] Local profile onboarding (stack, level, region, goals) and a **For you** feed (no account needed)
- [ ] Weekly digest: email + Telegram/WhatsApp channel

## Phase 4: Expo mobile app v1 *(Sprints 5–8)*

```
/app                      Expo (managed) project, TypeScript, expo-router
  ├─ app/(tabs)/          For you · Explore · Saved · Profile
  ├─ app/e/[slug].tsx     Event detail (deep-link target)
  ├─ lib/api.ts           Reads /api/v1/events.json, offline cache
  ├─ lib/notify.ts        FCM topic subscriptions + local deadline reminders
  └─ lib/profile.ts       On-device profile and saved events
```

- [ ] Onboarding → For you feed; Explore with the same filters as the web
- [ ] Save → local reminders at 3 days and 1 day before the deadline; add to the system calendar
- [ ] Push: GitHub Actions compares events against the previous run and sends to FCM topics (`cat_*`, `region_*`, `tag_*`, `type_*`)
- [ ] Offline cache, dark and light themes, haptics, animated wordmark on the splash screen
- [ ] Universal Links / App Links for `/e/<slug>` (needs D4)
- [ ] TestFlight + Play internal testing → store launch
- [ ] v1.1: home-screen widget ("Next deadline")

> Apple guideline 4.2: the app must offer native value (notifications, widgets, offline use). A thin wrapper around the website will be rejected.

## Phase 5: Accounts and career capital *(Sprints 9+)*

- [ ] Supabase Auth (GitHub and Google sign-in); saves and profile sync across web and app
- [ ] Application tracker: Saved → Applied → Building → Submitted → Result
- [ ] Team finder board for each event
- [ ] Public builder profile `/@handle` with verifiable participation and wins
- [ ] **HackSearch Wrapped**: a shareable year-in-review card
- [ ] Later: sponsor/recruiter search over profiles (revenue)

---

## Prerequisites checklist

- [ ] Apple Developer Program (\$99/yr)
- [ ] Google Play Console (\$25 one-time)
- [ ] Firebase project (FCM) and an Expo/EAS account
- [ ] Supabase project (Phase 5)
- [ ] Domain purchase (before the Phase 4 store launch)

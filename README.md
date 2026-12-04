# MatchRewind AI

Cricket fan catch-up dashboard that uses historical IPL chases to demonstrate a spoiler-free live-match experience.

## Features
- **60 Historical IPL Chases**: Searchable by team, venue, date, and season, loaded on demand from local `data/`.
- **Live-Style Replay & Speed Controls**: Play/pause at `1x`, `2x`, `4x`, step forward/backward, and mark when you leave (`Since I left`).
- **AI Catch-Up & Quick Catch-Up (30s)**: Structured 4-section recaps (`What You Missed`, `Biggest Turning Point`, `Why It Matters`, `What to Watch Next`) or 3-bullet 30-second summaries tailored for `Casual fan` and `Cricket expert` modes via Gemini (`google-genai`), with automatic rule-based fallback.
- **Ask the Match**: Contextual Q&A grounded strictly in deliveries up to the current replay over.
- **Spoiler Shield**: Hides scores, stats, and momentum charts while revealing missed deliveries chronologically.
- **Momentum Intelligence**: Interactive required-run-rate chart with turning-point markers and a heuristic pressure index (0–100, distinct from win probability).

## Setup & Run Locally

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# Edit .env and set GEMINI_API_KEY (free tier: gemini-2.5-flash)
uvicorn main:app --reload
```

Production startup:
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Dataset Attribution & Limitations
- **Data Source & License**: Ball-by-ball IPL JSON data (v1.3.0) from [Cricsheet](https://cricsheet.org/), licensed under the **Open Data Commons Attribution License (ODC-By v1.0)**.
- **Historical Replay Limitations**: Replays demonstrate a live-match workflow using completed historical matches; minute-based rewind windows (`~5 min`, `~10 min`, `~20 min`) are estimated at ~45 seconds per legal ball because Cricsheet JSON does not include per-delivery timestamps. Heuristic chase pressure is not an actual win probability.

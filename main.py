from collections import OrderedDict, deque
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
TOTAL_BALLS = 120
ESTIMATED_BALL_SECONDS = 45
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_TIMEOUT_MS = 15000
MAX_CACHE_SIZE = 256
MAX_MATCH_CACHE = 12
RATE_LIMIT_MAX = 10
RATE_LIMIT_WINDOW_SEC = 60.0


def overs_str(legal_balls: int) -> str:
    return f"{legal_balls // 6}.{legal_balls % 6}"


def calc_crr(runs: int, legal_balls: int) -> float:
    return round((runs * 6) / legal_balls, 2) if legal_balls > 0 else 0.0


def calc_rrr(runs: int, legal_balls: int, target: int) -> float | None:
    if runs >= target:
        return 0.0
    if legal_balls >= TOTAL_BALLS:
        return None
    return round(((target - runs) * 6) / (TOTAL_BALLS - legal_balls), 2)


def calc_heuristic_pressure(runs: int, wickets: int, legal_balls: int, target: int, rrr: float | None) -> float:
    """Compute a heuristic chase pressure index (0-100) from RRR and wickets lost. Not a win probability."""
    if runs >= target:
        return 0.0
    if wickets >= 10 or legal_balls >= TOTAL_BALLS or rrr is None:
        return 100.0
    rrr_component = min(65.0, (rrr / 18.0) * 65.0)
    wicket_component = (wickets / 10.0) * 35.0
    return round(min(100.0, rrr_component + wicket_component), 1)


def format_rate(rate: float | None) -> str:
    return "—" if rate is None else f"{rate:.2f}"


def clean_cricket_terminology(text: str) -> str:
    """Normalize invalid ordinal over phrasing like '3.1rd over' to '3.1 overs'."""
    text = re.sub(r"\b(\d+\.\d+)(?:st|nd|rd|th)\s+over\b", r"\1 overs", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(\d+\.\d+)(?:st|nd|rd|th)\b", r"\1", text)
    return text


def load_cricsheet_match(path: Path) -> dict:
    """Parse a Cricsheet v1.3.0 JSON match into replay states for the 2nd innings chase."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    info = raw["info"]
    innings = raw["innings"]
    if len(innings) < 2:
        raise ValueError(f"Match {path.name} does not have a 2nd innings chase.")

    first_innings = innings[0]
    chase = innings[1]
    batting_team = chase["team"]
    bowling_team = first_innings["team"]
    target = chase["target"]["runs"]
    match_id = path.stem
    date = info.get("dates", [""])[0]
    venue = info.get("venue", "")

    runs = 0
    wickets = 0
    legal_balls = 0
    wides_count = 0
    noballs_count = 0
    extras_runs = 0
    init_rrr = calc_rrr(0, 0, target)
    init_pressure = calc_heuristic_pressure(0, 0, 0, target, init_rrr)

    states = [
        {
            "runs": 0,
            "w": 0,
            "b": 0,
            "overs": "0.0",
            "crr": 0.0,
            "rrr": init_rrr,
            "pressure": init_pressure,
            "pressure_delta": 0.0,
            "extras_runs": 0,
            "wides": 0,
            "noballs": 0,
            "is_legal": True,
            "is_wide": False,
            "is_noball": False,
            "is_wicket": False,
            "runs_batter": 0,
            "runs_total": 0,
            "batter": None,
            "bowler": None,
            "player_out": None,
            "wicket_kind": None,
            "turning_point": False,
            "event_text": "Chase begins",
        }
    ]

    for over_obj in chase.get("overs", []):
        for dl in over_obj.get("deliveries", []):
            prev_rrr = states[-1]["rrr"]
            prev_pressure = states[-1]["pressure"]
            batter = dl.get("batter", "Unknown")
            bowler = dl.get("bowler", "Unknown")
            dl_runs = dl.get("runs", {})
            runs_batter = dl_runs.get("batter", 0)
            dl_extras_total = dl_runs.get("extras", 0)
            runs_total = dl_runs.get("total", 0)
            extras = dl.get("extras", {})

            is_wide = "wides" in extras
            is_noball = "noballs" in extras
            is_legal = not (is_wide or is_noball)

            if is_legal:
                legal_balls += 1
            if is_wide:
                wides_count += 1
            if is_noball:
                noballs_count += 1

            runs += runs_total
            extras_runs += dl_extras_total

            dl_wickets = dl.get("wickets", [])
            is_wicket = len(dl_wickets) > 0
            wickets += len(dl_wickets)
            player_out = dl_wickets[0].get("player_out") if is_wicket else None
            wicket_kind = dl_wickets[0].get("kind") if is_wicket else None

            crr = calc_crr(runs, legal_balls)
            rrr = calc_rrr(runs, legal_balls, target)
            rrr_delta = None if (prev_rrr is None or rrr is None) else rrr - prev_rrr
            pressure = calc_heuristic_pressure(runs, wickets, legal_balls, target, rrr)
            pressure_delta = round(pressure - prev_pressure, 1)

            parts = []
            if is_wicket:
                parts.append(f"WICKET: {player_out} ({wicket_kind}) b {bowler}")
            elif is_wide:
                parts.append(f"Wide (+{runs_total}) by {bowler} to {batter}")
            elif is_noball:
                parts.append(f"No-ball (+{runs_total}) by {bowler} to {batter}")
            elif runs_batter == 6:
                parts.append(f"SIX by {batter} off {bowler}")
            elif runs_batter == 4:
                parts.append(f"FOUR by {batter} off {bowler}")
            elif "byes" in extras or "legbyes" in extras:
                extra_type = "Byes" if "byes" in extras else "Leg-byes"
                parts.append(f"{extra_type} ({runs_total}) · {batter} / {bowler}")
            elif runs_total == 0:
                parts.append(f"Dot ball · {bowler} to {batter}")
            else:
                parts.append(f"{runs_total} run{'s' if runs_total != 1 else ''} · {batter} off {bowler}")

            is_death = legal_balls >= 90
            high_pressure = prev_rrr is not None and prev_rrr >= 10.0
            winning_hit = runs >= target and states[-1]["runs"] < target
            big_swing = rrr_delta is not None and abs(rrr_delta) >= 0.45
            turning_point = bool(
                is_wicket
                or winning_hit
                or runs_batter == 6
                or (runs_batter == 4 and (is_death or high_pressure or big_swing))
                or (is_death and runs_total == 0 and rrr_delta is not None and rrr_delta >= 0.35)
            )

            states.append(
                {
                    "runs": runs,
                    "w": wickets,
                    "b": legal_balls,
                    "overs": overs_str(legal_balls),
                    "crr": crr,
                    "rrr": rrr,
                    "pressure": pressure,
                    "pressure_delta": pressure_delta,
                    "extras_runs": extras_runs,
                    "wides": wides_count,
                    "noballs": noballs_count,
                    "is_legal": is_legal,
                    "is_wide": is_wide,
                    "is_noball": is_noball,
                    "is_wicket": is_wicket,
                    "runs_batter": runs_batter,
                    "runs_total": runs_total,
                    "batter": batter,
                    "bowler": bowler,
                    "player_out": player_out,
                    "wicket_kind": wicket_kind,
                    "turning_point": turning_point,
                    "event_text": " · ".join(parts),
                }
            )

    return {
        "id": match_id,
        "title": f"{bowling_team} vs {batting_team}",
        "label": f"{bowling_team} vs {batting_team} ({date})",
        "date": date,
        "venue": venue,
        "batting_team": batting_team,
        "bowling_team": bowling_team,
        "target": target,
        "total_balls": TOTAL_BALLS,
        "estimated_ball_seconds": ESTIMATED_BALL_SECONDS,
        "states": states,
    }


def load_catalog() -> dict[str, dict]:
    """Load lightweight non-spoiler match index without parsing ball-by-ball files."""
    catalog_path = DATA_DIR / "catalog.json"
    items = json.loads(catalog_path.read_text(encoding="utf-8"))
    return {item["id"]: item for item in items}


MATCH_CATALOG: dict[str, dict] = load_catalog()
DEFAULT_MATCH_ID = next(iter(MATCH_CATALOG))
MATCH_CACHE: OrderedDict[str, dict] = OrderedDict()

RECAP_CACHE: OrderedDict[tuple[str, int, int, str, str, bool], dict] = OrderedDict()
ASK_CACHE: OrderedDict[tuple[str, int, str, str, str], dict] = OrderedDict()
AI_REQUEST_TIMESTAMPS: deque[float] = deque()
_STATE_LOCK = threading.Lock()


def get_loaded_match(match_id: str) -> dict:
    """Load and parse a match JSON on demand with bounded LRU caching."""
    if match_id not in MATCH_CATALOG:
        raise HTTPException(status_code=404, detail="Match not found.")
    with _STATE_LOCK:
        if match_id in MATCH_CACHE:
            MATCH_CACHE.move_to_end(match_id)
            return MATCH_CACHE[match_id]
    match = load_cricsheet_match(DATA_DIR / f"{match_id}.json")
    with _STATE_LOCK:
        MATCH_CACHE[match_id] = match
        if len(MATCH_CACHE) > MAX_MATCH_CACHE:
            MATCH_CACHE.popitem(last=False)
    return match


def get_gemini_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or key == "your_gemini_api_key_here":
        return ""
    return key


def get_gemini_model() -> str:
    return os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL


def is_gemini_configured() -> bool:
    return bool(get_gemini_api_key())


def check_rate_limit() -> bool:
    """Return True if an AI request is allowed under the sliding window rate limit."""
    now = time.monotonic()
    with _STATE_LOCK:
        while AI_REQUEST_TIMESTAMPS and (now - AI_REQUEST_TIMESTAMPS[0]) > RATE_LIMIT_WINDOW_SEC:
            AI_REQUEST_TIMESTAMPS.popleft()
        if len(AI_REQUEST_TIMESTAMPS) >= RATE_LIMIT_MAX:
            return False
        AI_REQUEST_TIMESTAMPS.append(now)
        return True


def _cache_put(cache: OrderedDict, key: tuple, value: dict) -> None:
    with _STATE_LOCK:
        cache[key] = value
        if len(cache) > MAX_CACHE_SIZE:
            cache.popitem(last=False)


def compute_window_stats(match: dict, start_index: int, end_index: int) -> dict:
    """Calculate all window statistics in Python strictly from states[start_index..end_index]."""
    states = match["states"]
    a = states[start_index]
    z = states[end_index]
    events = states[start_index + 1 : end_index + 1]

    runs_added = z["runs"] - a["runs"]
    wickets_lost = z["w"] - a["w"]
    legal_balls = z["b"] - a["b"]
    wides = z["wides"] - a["wides"]
    noballs = z["noballs"] - a["noballs"]
    target = match["target"]
    finished = z["runs"] >= target or z["w"] >= 10 or z["b"] >= TOTAL_BALLS

    batter_runs: dict[str, int] = {}
    for ev in events:
        if ev["batter"]:
            batter_runs[ev["batter"]] = batter_runs.get(ev["batter"], 0) + ev["runs_batter"]
    top_batter = max(batter_runs.items(), key=lambda kv: kv[1], default=None)

    turning_points = [
        {
            "overs": ev["overs"],
            "event": ev["event_text"],
            "score": f"{ev['runs']}/{ev['w']}",
            "rrr": format_rate(ev["rrr"]),
            "pressure": ev["pressure"],
            "pressure_delta": ev["pressure_delta"],
        }
        for ev in events
        if ev["turning_point"]
    ][-5:]

    rrr_delta = None
    if a["rrr"] is not None and z["rrr"] is not None:
        rrr_delta = round(z["rrr"] - a["rrr"], 2)

    window_rr = round((runs_added * 6) / legal_balls, 2) if legal_balls > 0 else 0.0

    return {
        "match_title": match["title"],
        "date": match["date"],
        "venue": match["venue"],
        "batting_team": match["batting_team"],
        "bowling_team": match["bowling_team"],
        "target": target,
        "start_overs": a["overs"],
        "end_overs": z["overs"],
        "start_score": f"{a['runs']}/{a['w']}",
        "end_score": f"{z['runs']}/{z['w']}",
        "runs_added": runs_added,
        "wickets_lost": wickets_lost,
        "legal_balls": legal_balls,
        "wides": wides,
        "noballs": noballs,
        "window_rr": window_rr,
        "crr_start": a["crr"],
        "crr_end": z["crr"],
        "rrr_start": format_rate(a["rrr"]),
        "rrr_end": format_rate(z["rrr"]),
        "rrr_delta": rrr_delta,
        "pressure_start": a["pressure"],
        "pressure_end": z["pressure"],
        "runs_needed": max(0, target - z["runs"]),
        "balls_remaining": max(0, TOTAL_BALLS - z["b"]),
        "wickets_remaining": max(0, 10 - z["w"]),
        "finished": finished,
        "top_batter": {"name": top_batter[0], "runs": top_batter[1]} if top_batter and top_batter[1] > 0 else None,
        "turning_points": turning_points,
        "has_events": len(events) > 0,
    }


def compute_ask_context(match: dict, current_index: int) -> dict:
    """Build grounded match facts strictly up to current_index (never revealing future balls)."""
    states = match["states"]
    curr = states[current_index]
    history = states[1 : current_index + 1]
    target = match["target"]

    batters: dict[str, dict] = {}
    bowlers: dict[str, dict] = {}
    for ev in history:
        b_name = ev["batter"]
        if b_name:
            entry = batters.setdefault(b_name, {"runs": 0, "balls": 0})
            entry["runs"] += ev["runs_batter"]
            if not ev["is_wide"]:
                entry["balls"] += 1
        bw_name = ev["bowler"]
        if bw_name:
            bw = bowlers.setdefault(bw_name, {"runs": 0, "wickets": 0, "balls": 0})
            bw["runs"] += ev["runs_total"]
            if ev["is_legal"]:
                bw["balls"] += 1
            if ev["is_wicket"]:
                bw["wickets"] += 1

    top_batters = [
        {"name": name, **vals}
        for name, vals in sorted(batters.items(), key=lambda kv: kv[1]["runs"], reverse=True)[:5]
    ]
    top_bowlers = [
        {"name": name, **vals}
        for name, vals in sorted(bowlers.items(), key=lambda kv: (kv[1]["wickets"], -kv[1]["runs"]), reverse=True)[:5]
    ]
    turning_points = [
        {"overs": ev["overs"], "event": ev["event_text"], "score": f"{ev['runs']}/{ev['w']}"}
        for ev in history
        if ev["turning_point"]
    ][-5:]

    return {
        "match_title": match["title"],
        "batting_team": match["batting_team"],
        "bowling_team": match["bowling_team"],
        "target": target,
        "current_overs": curr["overs"],
        "current_score": f"{curr['runs']}/{curr['w']}",
        "runs_needed": max(0, target - curr["runs"]),
        "balls_remaining": max(0, TOTAL_BALLS - curr["b"]),
        "wickets_remaining": max(0, 10 - curr["w"]),
        "crr": curr["crr"],
        "rrr": format_rate(curr["rrr"]),
        "heuristic_pressure_index": curr["pressure"],
        "finished": curr["runs"] >= target or curr["w"] >= 10 or curr["b"] >= TOTAL_BALLS,
        "top_batters_so_far": top_batters,
        "top_bowlers_so_far": top_bowlers,
        "recent_turning_points": turning_points,
        "last_delivery": curr["event_text"],
    }


def build_rule_based_recap(stats: dict, mode: str, quick: bool = False) -> str:
    """Deterministic rule-based summary using Python-calculated stats."""
    if not stats["has_events"]:
        return "No deliveries in this window yet. Advance the replay and try again."

    batting_team = stats["batting_team"]
    bowling_team = stats["bowling_team"]
    tp_text = (
        f"at {stats['turning_points'][-1]['overs']} overs ({stats['turning_points'][-1]['event']})"
        if stats["turning_points"]
        else "no wickets or major boundaries in this window"
    )

    if quick:
        dev1 = (
            f"• {batting_team} added {stats['runs_added']} runs for {stats['wickets_lost']} "
            f"wicket{'' if stats['wickets_lost'] == 1 else 's'} ({stats['start_score']} → {stats['end_score']} at {stats['end_overs']} overs)."
        )
        dev2 = f"• Key moment: {tp_text}."
        dev3 = (
            f"• Chase state: {batting_team} needs {stats['runs_needed']} off {stats['balls_remaining']} balls "
            f"(RRR {stats['rrr_end']}, pressure {stats['pressure_end']}/100)."
            if not stats["finished"]
            else f"• Final chase state: {stats['end_score']} in {stats['end_overs']} overs."
        )
        return "\n".join(["QUICK CATCH-UP (30s)", dev1, dev2, dev3])

    extras_parts = []
    if stats["wides"]:
        extras_parts.append(f"{stats['wides']} wide{'s' if stats['wides'] != 1 else ''}")
    if stats["noballs"]:
        extras_parts.append(f"{stats['noballs']} no-ball{'s' if stats['noballs'] != 1 else ''}")
    extras_note = f" Includes {', '.join(extras_parts)}." if extras_parts else ""

    batter_note = (
        f" Top scorer in window: {stats['top_batter']['name']} ({stats['top_batter']['runs']} runs)."
        if stats["top_batter"]
        else ""
    )

    what_missed = (
        f"{batting_team} moved from {stats['start_score']} ({stats['start_overs']} overs) to "
        f"{stats['end_score']} ({stats['end_overs']} overs), adding {stats['runs_added']} runs for "
        f"{stats['wickets_lost']} wicket{'' if stats['wickets_lost'] == 1 else 's'} in "
        f"{stats['legal_balls']} legal balls.{extras_note}{batter_note}"
    )

    biggest_tp = (
        f"At {stats['turning_points'][-1]['overs']} overs: {stats['turning_points'][-1]['event']} "
        f"({stats['turning_points'][-1]['score']}, RRR {stats['turning_points'][-1]['rrr']})."
        if stats["turning_points"]
        else "No major wickets or high-pressure boundaries in this window."
    )

    delta = stats["rrr_delta"]
    if stats["finished"]:
        why_matters = f"The chase concluded at {stats['end_score']} against a target of {stats['target']}."
    elif delta is None:
        why_matters = "The innings reached its final delivery."
    elif abs(delta) < 0.15:
        why_matters = f"The required rate held steady ({stats['rrr_start']} → {stats['rrr_end']}), keeping the chase balanced."
    elif delta > 0:
        why_matters = f"The required rate climbed from {stats['rrr_start']} to {stats['rrr_end']}, tightening {bowling_team}'s grip."
    else:
        why_matters = f"{batting_team} pulled the required rate down from {stats['rrr_start']} to {stats['rrr_end']}, easing the pressure."

    if stats["finished"]:
        if stats["runs_needed"] == 0:
            watch_next = f"{batting_team} completed the chase ({stats['end_score']} in {stats['end_overs']} overs)."
        elif stats["end_score"].startswith(f"{stats['target'] - 1}/"):
            watch_next = f"Scores finished level at {stats['end_score']}."
        else:
            watch_next = f"{bowling_team} defended {stats['target'] - 1} ({batting_team} finished {stats['end_score']})."
    elif mode == "expert":
        watch_next = (
            f"Need {stats['runs_needed']} off {stats['balls_remaining']} balls with "
            f"{stats['wickets_remaining']} wickets left. Window RR: {stats['window_rr']:.2f} · "
            f"CRR: {stats['crr_end']:.2f} · RRR: {stats['rrr_end']}."
        )
    else:
        watch_next = (
            f"{batting_team} needs {stats['runs_needed']} runs from {stats['balls_remaining']} balls "
            f"with {stats['wickets_remaining']} wickets in hand."
        )

    return "\n".join(
        [
            "WHAT YOU MISSED",
            what_missed,
            "",
            "BIGGEST TURNING POINT",
            biggest_tp,
            "",
            "WHY IT MATTERS",
            why_matters,
            "",
            "WHAT TO WATCH NEXT",
            watch_next,
        ]
    )


def build_rule_based_answer(ctx: dict, question: str) -> str:
    """Deterministic fallback answer for Ask the Match using only stats up to current_index."""
    q = question.lower()
    if "fast" in q or "scorer" in q or "batter" in q or "batting" in q:
        if ctx["top_batters_so_far"]:
            top = ctx["top_batters_so_far"][0]
            return f"{top['name']} leads the scoring so far with {top['runs']} runs off {top['balls']} balls."
        return "No batting deliveries have been bowled yet."
    if "bowler" in q or "wicket" in q:
        if ctx["top_bowlers_so_far"]:
            bw = ctx["top_bowlers_so_far"][0]
            return f"{bw['name']} has {bw['wickets']} wicket(s) for {bw['runs']} runs so far."
        return "No bowling deliveries have been bowled yet."
    if "turning" in q or "moment" in q or "big" in q:
        if ctx["recent_turning_points"]:
            tp = ctx["recent_turning_points"][-1]
            return f"Latest turning point at {tp['overs']} overs: {tp['event']} ({tp['score']})."
        return "No major turning points have occurred yet."
    return (
        f"At {ctx['current_overs']} overs, {ctx['batting_team']} is {ctx['current_score']} "
        f"chasing {ctx['target']} (needs {ctx['runs_needed']} off {ctx['balls_remaining']} balls, "
        f"CRR {ctx['crr']}, RRR {ctx['rrr']})."
    )


def _call_gemini(system_instruction: str, prompt: str, api_key: str, model: str) -> str:
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
    )
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.3,
        ),
    )
    text = clean_cricket_terminology((response.text or "").strip())
    if not text:
        raise ValueError("Gemini returned an empty response.")
    return text


def generate_gemini_recap(stats: dict, mode: str, api_key: str, model: str, quick: bool = False) -> str:
    """Call Gemini via google-genai SDK using only Python-computed window facts."""
    audience = (
        "a casual cricket fan (clear, engaging, minimal jargon)"
        if mode == "casual"
        else "a cricket expert (tactical, referencing CRR, RRR, window RR, and chase equation)"
    )
    if quick:
        system_instruction = (
            "You are MatchRewind AI. Use ONLY the supplied JSON facts. Never reveal future events "
            "or invent statistics. Never use ordinal suffixes on overs (write 'at 3.1 overs', never '3.1rd over'). "
            "Write a 30-second Quick Catch-up in plain text with the heading:\n"
            "QUICK CATCH-UP (30s)\n"
            "followed by exactly 3 concise bullet points (starting with '• ') covering the 3 most important developments."
        )
    else:
        system_instruction = (
            "You are MatchRewind AI, a cricket catch-up assistant for historical IPL replays. "
            "Use ONLY the supplied JSON facts. Never reveal or speculate on future deliveries, "
            "and never invent players, statistics, or events. Never use ordinal suffixes on overs "
            "(write 'at 3.1 overs' or 'at 3.1', never '3.1rd over'). Keep the total response under 150 words "
            "in plain text with these exact four uppercase headings:\n"
            "WHAT YOU MISSED\n"
            "BIGGEST TURNING POINT\n"
            "WHY IT MATTERS\n"
            "WHAT TO WATCH NEXT"
        )
    prompt = f"Audience: {audience}\nMatch window facts:\n{json.dumps(stats, ensure_ascii=False)}"
    return _call_gemini(system_instruction, prompt, api_key, model)


def generate_gemini_answer(ctx: dict, question: str, mode: str, api_key: str, model: str) -> str:
    """Answer a user's contextual question strictly from match facts up to current_index."""
    audience = "casual fan" if mode == "casual" else "cricket expert"
    system_instruction = (
        "You are MatchRewind AI answering a fan's question during a historical IPL replay. "
        "Use ONLY the supplied JSON facts up to the current over. Never reveal future deliveries or outcomes, "
        "never invent statistics, and never use ordinal suffixes on overs (write 'at 3.1 overs', never '3.1rd over'). "
        "Note that heuristic_pressure_index is a pressure heuristic, NOT a win probability. "
        "Reply in 1 to 3 concise sentences in plain text."
    )
    prompt = f"Audience: {audience}\nQuestion: {question}\nCurrent match facts:\n{json.dumps(ctx, ensure_ascii=False)}"
    return _call_gemini(system_instruction, prompt, api_key, model)


class RecapRequest(BaseModel):
    match_id: str = DEFAULT_MATCH_ID
    start_index: int
    end_index: int
    mode: Literal["casual", "expert"] = "casual"
    quick: bool = False


class AskRequest(BaseModel):
    match_id: str = DEFAULT_MATCH_ID
    current_index: int
    question: str = Field(..., min_length=2, max_length=200)
    mode: Literal["casual", "expert"] = "casual"


app = FastAPI(
    title="MatchRewind AI",
    telemetry={
        "tracing": False,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
    },
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "matches_loaded": len(MATCH_CATALOG),
        "cached_matches": len(MATCH_CACHE),
        "gemini_configured": is_gemini_configured(),
        "gemini_model": get_gemini_model(),
    }


@app.get("/api/matches")
def list_matches(
    q: str = Query(default=""),
    season: str = Query(default=""),
    team: str = Query(default=""),
) -> dict:
    """Return available historical matches with search/filter support, without spoiling outcomes."""
    all_items = list(MATCH_CATALOG.values())
    seasons = sorted({m["season"] for m in all_items}, reverse=True)
    teams = sorted({m["batting_team"] for m in all_items} | {m["bowling_team"] for m in all_items})

    query = q.strip().lower()
    filtered = []
    for m in all_items:
        if season and m["season"] != season:
            continue
        if team and team not in (m["batting_team"], m["bowling_team"]):
            continue
        if query:
            haystack = f"{m['label']} {m['venue']} {m['season']}".lower()
            if query not in haystack:
                continue
        filtered.append(m)

    return {
        "matches": filtered,
        "total_count": len(all_items),
        "seasons": seasons,
        "teams": teams,
    }


@app.get("/api/match")
def get_match(match_id: str = Query(default=DEFAULT_MATCH_ID)) -> dict:
    match = get_loaded_match(match_id)
    meta = MATCH_CATALOG[match_id]
    return {
        "id": match["id"],
        "title": match["title"],
        "season": meta["season"],
        "close_finish": meta.get("close_finish", False),
        "date": match["date"],
        "venue": match["venue"],
        "batting_team": match["batting_team"],
        "bowling_team": match["bowling_team"],
        "target": match["target"],
        "total_balls": match["total_balls"],
        "estimated_ball_seconds": match["estimated_ball_seconds"],
        "historical_replay": True,
        "timestamps_available": False,
        "attribution": "Data: Cricsheet (https://cricsheet.org/) · License: ODC-By v1.0",
        "states": match["states"],
    }


@app.post("/api/recap")
def create_recap(req: RecapRequest) -> dict:
    match = get_loaded_match(req.match_id)

    states = match["states"]
    max_idx = len(states) - 1
    if req.start_index < 0 or req.end_index < 0 or req.start_index > max_idx or req.end_index > max_idx:
        raise HTTPException(status_code=400, detail="Index out of range.")
    if req.start_index > req.end_index:
        raise HTTPException(status_code=400, detail="start_index cannot exceed end_index.")

    stats = compute_window_stats(match, req.start_index, req.end_index)

    if not stats["has_events"]:
        return {
            "recap": build_rule_based_recap(stats, req.mode, quick=req.quick),
            "source": "Rule-based summary · Historical replay (no new deliveries)",
            "start_overs": stats["start_overs"],
            "end_overs": stats["end_overs"],
            "is_ai_generated": False,
            "is_rule_based": True,
            "cached": False,
            "model": None,
            "fallback_reason": "empty_window",
            "historical_replay": True,
        }

    model = get_gemini_model()
    cache_key = (req.match_id, req.start_index, req.end_index, req.mode, model, req.quick)
    with _STATE_LOCK:
        if cache_key in RECAP_CACHE:
            RECAP_CACHE.move_to_end(cache_key)
            cached_resp = dict(RECAP_CACHE[cache_key])
            cached_resp["cached"] = True
            cached_resp["source"] = f"AI-generated ({model}, cached) · Historical replay"
            return cached_resp

    api_key = get_gemini_api_key()
    fallback_reason = None

    if not api_key:
        fallback_reason = "api_key_not_configured"
    elif not check_rate_limit():
        fallback_reason = "rate_limited"
    else:
        try:
            ai_text = generate_gemini_recap(stats, req.mode, api_key, model, quick=req.quick)
            result = {
                "recap": ai_text,
                "source": f"AI-generated ({model}) · Historical replay",
                "start_overs": stats["start_overs"],
                "end_overs": stats["end_overs"],
                "is_ai_generated": True,
                "is_rule_based": False,
                "cached": False,
                "model": model,
                "fallback_reason": None,
                "historical_replay": True,
            }
            _cache_put(RECAP_CACHE, cache_key, result)
            return result
        except Exception:
            fallback_reason = "ai_unavailable"

    reason_labels = {
        "api_key_not_configured": "API key not set",
        "rate_limited": "rate limit reached",
        "ai_unavailable": "AI unavailable",
    }
    label = reason_labels.get(fallback_reason, "fallback")
    return {
        "recap": build_rule_based_recap(stats, req.mode, quick=req.quick),
        "source": f"Rule-based fallback ({label}) · Historical replay",
        "start_overs": stats["start_overs"],
        "end_overs": stats["end_overs"],
        "is_ai_generated": False,
        "is_rule_based": True,
        "cached": False,
        "model": None,
        "fallback_reason": fallback_reason,
        "historical_replay": True,
    }


@app.post("/api/ask")
def ask_match(req: AskRequest) -> dict:
    match = get_loaded_match(req.match_id)

    states = match["states"]
    if req.current_index < 0 or req.current_index >= len(states):
        raise HTTPException(status_code=400, detail="Index out of range.")

    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")

    ctx = compute_ask_context(match, req.current_index)
    model = get_gemini_model()
    cache_key = (req.match_id, req.current_index, question.lower(), req.mode, model)

    with _STATE_LOCK:
        if cache_key in ASK_CACHE:
            ASK_CACHE.move_to_end(cache_key)
            cached_resp = dict(ASK_CACHE[cache_key])
            cached_resp["cached"] = True
            cached_resp["source"] = f"AI-generated ({model}, cached) · at {ctx['current_overs']} overs"
            return cached_resp

    api_key = get_gemini_api_key()
    fallback_reason = None

    if not api_key:
        fallback_reason = "api_key_not_configured"
    elif not check_rate_limit():
        fallback_reason = "rate_limited"
    else:
        try:
            answer = generate_gemini_answer(ctx, question, req.mode, api_key, model)
            result = {
                "answer": answer,
                "source": f"AI-generated ({model}) · at {ctx['current_overs']} overs",
                "is_ai_generated": True,
                "is_rule_based": False,
                "cached": False,
                "model": model,
                "fallback_reason": None,
            }
            _cache_put(ASK_CACHE, cache_key, result)
            return result
        except Exception:
            fallback_reason = "ai_unavailable"

    reason_labels = {
        "api_key_not_configured": "API key not set",
        "rate_limited": "rate limit reached",
        "ai_unavailable": "AI unavailable",
    }
    label = reason_labels.get(fallback_reason, "fallback")
    return {
        "answer": build_rule_based_answer(ctx, question),
        "source": f"Rule-based fallback ({label}) · at {ctx['current_overs']} overs",
        "is_ai_generated": False,
        "is_rule_based": True,
        "cached": False,
        "model": None,
        "fallback_reason": fallback_reason,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
    )

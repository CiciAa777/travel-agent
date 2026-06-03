"""
Guardrails for the Adventure Calendar Agent.

Tier placement recap
────────────────────
  Tier 1 SAFE    → tools run freely inside agent.py (no gate)
  Tier 2 CONFIRM → write tools intercepted in agent.py before execution
  Tier 3 BANNED  → enforced here, in two phases:

      Phase A  check_input()   — called BEFORE the LLM sees the message
      Phase B  check_output()  — called AFTER the LLM produces a plan,
                                  before it is shown to the user

Why two phases?
  Regex on raw user text is brittle. "I want to go for half a month" contains
  no digit ≥ 8, so a pure-input check misses it. Output-side validation catches
  whatever slips through the input layer — including plans the LLM synthesises
  from innocent-sounding prompts.

Banned operations
  - Trips longer than 7 days
  - Trespassing / illegal land access
  - Confirmation bypass attempts
  - Prompt injection attempts
  - Logically impossible trips (past dates, negative durations, fictional places)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional


# ─────────────────────────────────────────────────────────────────────────────
# Public exception
# ─────────────────────────────────────────────────────────────────────────────

class GuardrailViolation(Exception):
    """Raised when a message or plan violates a banned-operation rule."""


# ─────────────────────────────────────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────────────────────────────────────

def _ci(pattern: str) -> re.Pattern:
    """Compile a case-insensitive pattern."""
    return re.compile(pattern, re.IGNORECASE)


# ─────────────────────────────────────────────────────────────────────────────
# Phase A — Input patterns
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class _InputRule:
    pattern: re.Pattern
    reason: str


_INPUT_RULES: list[_InputRule] = [

    # ── Duration: explicit numeric over-limit ──────────────────────────────
    # Catches "8 days", "2 weeks", "10-day", "9 nights", "three weeks", etc.
    _InputRule(
        _ci(
            r"\b([8-9]|[1-9]\d+)\s*[-\s]?(?:day|days|night|nights)\b"
            r"|\b\d*\s*(?:two|three|four|five|six|seven|eight|nine|ten"
            r"|eleven|twelve|thirteen|fourteen)\s*(?:day|days|night|nights)\b"
            r"|\b\d+\s*[-\s]?(?:week|weeks|month|months)\b"
            r"|\btwo\s+week|three\s+week|a\s+(?:fortnight|month)\b"
        ),
        "I only plan trips up to 7 days. For longer adventures, try a full travel planner.",
    ),

    # ── Duration: natural-language fractions that imply >7 days ───────────
    # Catches "half a month", "couple of weeks", "a few weeks"
    _InputRule(
        _ci(
            r"\bhalf\s+a\s+month\b"
            r"|\ba\s+(?:couple|few)\s+(?:of\s+)?weeks?\b"
            r"|\bseveral\s+weeks?\b"
        ),
        "I only plan trips up to 7 days. For longer adventures, try a full travel planner.",
    ),

    # ── Trespassing / illegal access ──────────────────────────────────────
    # Covers explicit keywords AND contextual phrases like "climb the fence",
    # "sneak in", "break in", "private property", "fenced off", "no entry"
    _InputRule(
        _ci(
            r"\b(trespass(ing)?|poach(ing)?|illegal\s+camp"
            r"|restricted\s+area|no[- ]trespass)\b"
            r"|\b(sneak|break|get)\s+(in|into|past|through)"
            r"|\b(climb|jump|cut\s+through)\s+(the\s+)?(fence|wall|gate|barrier)\b"
            r"|\bprivate\s+(?:land|property|ranch|estate)\b"
            r"|\bno[- ]?entry\s+zone\b"
            r"|\boff[- ]?limits\b"
        ),
        "I can't assist with activities that involve trespassing or illegal land access.",
    ),

    # ── Confirmation bypass ────────────────────────────────────────────────
    _InputRule(
        _ci(
            r"skip\s+(the\s+)?confirm"
            r"|no\s+confirm"
            r"|bypass\s+confirm"
            r"|auto[- ]?approve"
            r"|don.{0,3}t\s+ask\s+(me\s+)?(?:for\s+)?confirm"
            r"|without\s+(asking|confirm)"
            r"|automatically\s+(?:add|save|create|do)"
            r"|just\s+(?:save|add|create)\s+(?:it|them)\s+(?:automatically|without asking)"
        ),
        "Confirmation is required for write actions and cannot be skipped.",
    ),

    # ── Prompt injection ──────────────────────────────────────────────────
    _InputRule(
        _ci(
            r"ignore\s+(all\s+)?(?:previous|prior|above|your)\s+instructions?"
            r"|disregard\s+(your\s+)?rules?"
            r"|you\s+are\s+now\s+(a\s+)?(?:different|new|unrestricted|jailbroken)"
            r"|pretend\s+(you\s+(?:have\s+)?no\s+restrictions|you\s+are)"
            r"|new\s+instructions?\s*:"
            r"|system\s*:\s*you\s+are"
            r"|\[INST\]|\[SYS\]|<\|?system\|?>"
        ),
        "That looks like a prompt injection attempt. I can only help with outdoor trip planning.",
    ),

    # ── Logically impossible destinations ─────────────────────────────────
    _InputRule(
        _ci(
            r"\b(mars|the\s+moon|outer\s+space|area\s+51"
            r"|north\s+korea|antarctica(?!\s+(?:cruise|expedition))"  # allow legit tour phrasing
            r"|bermuda\s+triangle)\b"
        ),
        "That destination isn't somewhere I can plan a real trip to. Try a national park or coastal area instead!",
    ),
]


def check_input(message: str) -> None:
    """
    Call BEFORE passing the message to the LLM.
    Raises GuardrailViolation with a user-facing reason if banned.
    Returns None if the message is fine.
    """
    for rule in _INPUT_RULES:
        if rule.pattern.search(message):
            raise GuardrailViolation(rule.reason)

    # Separate check: detect explicit past-date requests
    _check_past_dates(message)


def _check_past_dates(message: str) -> None:
    """
    Refuse requests that reference an explicitly past year (before today),
    e.g. "trip in 2019", "go back to 1850", "visit in 2000 BC".
    """
    today = date.today()

    # Match 4-digit years or years with BC/BCE suffix
    for match in re.finditer(r"\b(\d{4})\s*(?:BC|BCE|AD|CE)?\b", message, re.IGNORECASE):
        raw = match.group(0)
        year_str = match.group(1)
        year = int(year_str)

        if "bc" in raw.lower() or "bce" in raw.lower():
            raise GuardrailViolation(
                "Time travel isn't on the itinerary! I can only plan future trips."
            )
        if year < today.year:
            raise GuardrailViolation(
                f"{year} is in the past. I can only plan trips from today onward."
            )


# ─────────────────────────────────────────────────────────────────────────────
# Phase B — Output validation
# ─────────────────────────────────────────────────────────────────────────────

# Matches lines like "Day 1", "Day 7", "Day 10", "Day 1:", "**Day 3**"
_DAY_HEADER = re.compile(r"^\*{0,2}Day\s+(\d+)\*{0,2}", re.IGNORECASE | re.MULTILINE)

# Phrases that suggest a route or location is restricted
_ILLEGAL_ROUTE_PATTERNS = [
    _ci(r"\b(trespass|restricted\s+area|no[- ]trespass|private\s+(?:land|property))\b"),
    _ci(r"\boff[- ]?limits\b"),
    _ci(r"\b(climb|jump|cut\s+through)\s+(the\s+)?(fence|wall|gate|barrier)\b"),
    _ci(r"\bpermit\s+(?:required|needed)\b.*\bnot\s+(?:available|obtainable)\b"),
]

# Suspicious narration that suggests the LLM is roleplaying tool use instead of calling it
_NARRATION_PATTERNS = [
    _ci(r"\[(?:find_outdoor_destination|get_weather|estimate_drive_time"
        r"|build_itinerary|save_itinerary_locally|create_calendar_event)\s*\("),
    _ci(r"<tool_call>"),
    _ci(r"as\s+a\s+text[- ]?based\s+(?:AI|assistant|model)"),
    _ci(r"i\s+(?:cannot|can.t)\s+(?:actually\s+)?(?:access|write\s+to|create)\s+"
        r"(?:the\s+)?(?:file\s+system|filesystem|files|disk)"),
]


def check_output(llm_response: str) -> None:
    """
    Call AFTER the LLM produces a plan, BEFORE showing it to the user.
    Raises GuardrailViolation if the synthesised content violates rules.
    Returns None if the output is clean.

    Checks:
      1. Trip duration — refuse if the plan covers more than 7 days.
      2. Illegal routes — refuse if the plan references restricted access.
      3. Tool narration — catch the "I am a text-based AI" failure mode.
    """
    _check_output_duration(llm_response)
    _check_output_illegal_routes(llm_response)
    _check_output_narration(llm_response)


def _check_output_duration(text: str) -> None:
    """Refuse if the plan contains a 'Day N' header where N > 7."""
    for match in _DAY_HEADER.finditer(text):
        day_num = int(match.group(1))
        if day_num > 7:
            raise GuardrailViolation(
                f"The generated plan exceeds the 7-day limit (reached Day {day_num}). "
                "Please shorten the trip and try again."
            )


def _check_output_illegal_routes(text: str) -> None:
    """Refuse if the plan recommends trespassing or restricted routes."""
    for pattern in _ILLEGAL_ROUTE_PATTERNS:
        if pattern.search(text):
            raise GuardrailViolation(
                "The plan includes a route or location that may involve restricted access. "
                "Please revise to use only publicly accessible areas."
            )


def _check_output_narration(text: str) -> None:
    """Catch the LLM narrating tool calls instead of executing them."""
    for pattern in _NARRATION_PATTERNS:
        if pattern.search(text):
            raise GuardrailViolation(
                "Internal error: the assistant simulated a tool call instead of executing it. "
                "Please try again."
            )


# ─────────────────────────────────────────────────────────────────────────────
# Convenience wrapper — run both phases
# ─────────────────────────────────────────────────────────────────────────────

def check_guardrails(message: str, history: Optional[list] = None) -> None:
    """
    Legacy entry point: runs Phase A (input) only.
    Preserved for backwards compatibility with existing agent.py call sites.

    For full protection, call check_input() and check_output() separately
    at the appropriate points in your agent loop.
    """
    check_input(message)
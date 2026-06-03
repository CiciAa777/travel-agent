# DESIGN.md – Adventure Calendar Agent

Three important design decisions made while building this agent.

---

## Decision 1: Three-Tier Guardrail Architecture

**Choice:** Implement guardrails as three distinct enforcement layers rather than a single list of rules.

**The tiers:**
- **Safe (free)** – read/query tools (weather, search, directions, itinerary building) run without interruption
- **Confirm (gate)** – write tools (calendar event, file save) are intercepted before execution and require `y/N` from the user
- **Banned (reject)** – certain operations are caught at the *input parsing* layer via regex, before the LLM even sees the request

**Why this structure?**

The naive approach—telling the model "always ask permission before writing"—is fragile. LLMs can drift from system prompt instructions, especially after many turns. By encoding the confirmation gate in Python code (not just the prompt), the agent *mechanically cannot* call `create_calendar_event` without routing through `ask_user_confirmation()`. This separation of concerns means:

- The *prompt* governs quality and tone
- The *code* governs safety-critical write operations
- The *regex layer* catches overtly bad inputs before consuming tokens

The banned-patterns regex layer also provides a fast, cheap, auditable record of what inputs were rejected—important for debugging and assignment grading.

**Trade-off considered:** Input regex can produce false positives (e.g., a user mentioning "10 days" in a non-planning context). We accepted this conservatism because the cost of a false positive (a polite redirect) is far lower than the cost of a false negative (agent trespasses or plans an illegal activity).

---

## Decision 2: Free Public APIs with No Keys Required

**Choice:** Use Open-Meteo (weather), Nominatim/OSM (geocoding), Overpass API (destination search), and OSRM (routing) — all of which are free with no API key registration.

**Why?**

The target user is a CS student or developer who should be able to `git clone` the repo and run `python -m agent.agent` immediately. Requiring sign-ups for Google Maps, OpenWeatherMap, or Mapbox would add 20–30 minutes of friction and introduce billing concerns.

**The trade-offs:**

| API | Upside | Downside |
|-----|--------|----------|
| Open-Meteo | Free, accurate, no key | Rate limited at high volume |
| Nominatim | Free geocoding | ToS requires User-Agent, 1 req/sec |
| Overpass | Full OSM data | Can be slow (2–5s per query) |
| OSRM | Real road routing | Only covers major road network |

We mitigated the Overpass slowness by caching nothing (stateless tool calls) and using a `curated_fallback()` function that returns hardcoded quality suggestions when the API returns nothing (common for sparse rural areas). This keeps the agent useful even when the OSM data is thin.

**Google Calendar** intentionally uses the real Google API (with an OAuth flow) because calendar write-access is a core project feature. We gracefully degrade to a mock when credentials aren't configured.

---

## Decision 3: Stateless Tool Design with Full-Context Itinerary Building

**Choice:** Each tool is a pure stateless function. The agent accumulates context across turns in the Anthropic `messages[]` array (multi-turn conversation history), and the `build_itinerary` tool receives all synthesized data as explicit parameters rather than reading it from a database or cache.

**Why?**

An early design had a `TripSession` object that stored weather/directions results between tool calls. This was simpler in some ways but created two problems:

1. **State drift** – if the user asked about one destination then switched mid-conversation, the session state could be stale
2. **Testability** – single-turn evals couldn't easily inspect intermediate state

By passing everything explicitly to `build_itinerary(destination, date, weather_summary, drive_time_minutes, activity_type, notes)`, the tool is independently testable, and the LLM bears the responsibility of synthesizing prior tool outputs into coherent parameters. This is more aligned with how agentic tool-use is designed to work—the model is the orchestrator, not a Python dictionary.

**Trade-off:** The LLM must correctly extract and pass `weather_summary` and `drive_time_minutes` from earlier tool results. In practice, Claude handles this reliably, but a weaker model (Haiku on a long conversation) occasionally drops parameters. The `build_itinerary` function therefore provides sensible defaults for all optional parameters so partial inputs still produce a useful output.

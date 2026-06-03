"""
Adventure Calendar Agent
Uses OpenAI-compatible API (UCSD TritonAI) with tool-use to plan outdoor trips
and optionally saves approved plans to Google Calendar or local disk.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

from tools.weather import get_weather
from tools.places import find_outdoor_destination
from tools.directions import estimate_drive_time
from tools.itinerary import build_itinerary
from tools.calendar_tool import create_calendar_event
from tools.save_itinerary import save_itinerary_locally, SAVE_DIR
from agent.guardrails import check_input, check_output, GuardrailViolation


# ── Prompt loading ────────────────────────────────────────────────────────────

DEFAULT_SYSTEM_PROMPT = """
You are Adventure Calendar, a friendly outdoor-trip planning assistant.
Help users plan short outdoor day-trips or weekend getaways, max 7 days.
Use tools silently when useful. Never narrate tool calls.
After receiving sufficient tool results, stop calling tools and respond naturally.
"""


def load_system_prompt() -> str:
    prompt_path = os.environ.get(
        "AGENT_SYSTEM_PROMPT_PATH",
        os.path.join(os.path.dirname(__file__), "system_prompt.txt"),
    )

    try:
        with open(prompt_path, "r", encoding="utf-8") as f:
            prompt = f.read().strip()
            return prompt or DEFAULT_SYSTEM_PROMPT.strip()
    except FileNotFoundError:
        return DEFAULT_SYSTEM_PROMPT.strip()


SYSTEM_PROMPT = load_system_prompt()


# ── Tool definitions ──────────────────────────────────────────────────────────

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "find_outdoor_destination",
            "description": (
                "SAFE. Search for outdoor destinations near a location. "
                "Use this for broad discovery. Usually one destination search is enough. "
                "After searching, summarize options and ask the user to choose."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "near": {"type": "string", "description": "City or address to search near"},
                    "activity_type": {
                        "type": "string",
                        "description": "hiking, forest, beach, desert, camping, cycling, or park",
                    },
                    "max_results": {"type": "integer", "default": 3},
                },
                "required": ["near"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": (
                "SAFE. Get real weather forecast for a specific destination and date. "
                "Only call after the user has chosen a destination and provided dates. "
                "Never fabricate weather data."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "location": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD, defaults to today"},
                },
                "required": ["location"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "estimate_drive_time",
            "description": (
                "SAFE. Estimate driving distance and time between two locations. "
                "Only call this for a chosen destination, not every candidate option."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "origin": {"type": "string"},
                    "destination": {"type": "string"},
                },
                "required": ["origin", "destination"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "build_itinerary",
            "description": (
                "SAFE. Assemble a structured day-trip or weekend itinerary. "
                "Only call after destination, dates, trip type, activity style, and difficulty "
                "preference are reasonably clear. Do not call immediately after the user only "
                "selects a destination."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {"type": "string"},
                    "date": {"type": "string"},
                    "weather_summary": {"type": "string"},
                    "drive_time_minutes": {"type": "integer"},
                    "activity_type": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["destination", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_calendar_event",
            "description": (
                "REQUIRES USER CONFIRMATION. Creates a Google Calendar event for the trip. "
                "Only call after the user explicitly approves adding to calendar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                    "start_time": {"type": "string", "description": "HH:MM 24h"},
                    "end_time": {"type": "string", "description": "HH:MM 24h"},
                    "description": {"type": "string"},
                    "location": {"type": "string"},
                },
                "required": ["title", "date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_itinerary_locally",
            "description": (
                "REQUIRES USER CONFIRMATION. Saves the itinerary as a markdown file to disk. "
                "Only call after the user explicitly approves saving. "
                "Pass real markdown content, never fake function-call text."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "e.g. torrey_pines_2025-06-01.md",
                    },
                    "content": {
                        "type": "string",
                        "description": "The full markdown text to save",
                    },
                },
                "required": ["filename", "content"],
            },
        },
    },
]


CONFIRMATION_REQUIRED = {"create_calendar_event", "save_itinerary_locally"}

TOOL_FN_MAP = {
    "find_outdoor_destination": find_outdoor_destination,
    "get_weather": get_weather,
    "estimate_drive_time": estimate_drive_time,
    "build_itinerary": build_itinerary,
    "create_calendar_event": create_calendar_event,
    "save_itinerary_locally": save_itinerary_locally,
}


def run_tool(name: str, inputs: dict) -> str:
    fn = TOOL_FN_MAP.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool: {name}"})

    try:
        result = fn(**inputs)
        return json.dumps(result) if not isinstance(result, str) else result
    except Exception as exc:
        return json.dumps({"error": str(exc)})


def ask_user_confirmation(tool_name: str, inputs: dict) -> bool:
    print("\n⚠️  Confirmation required before writing:")
    print(f"   Tool  : {tool_name}")

    save_dir = os.environ.get("ITINERARY_SAVE_DIR", SAVE_DIR)

    if tool_name == "save_itinerary_locally":
        print(f"   File  : {os.path.join(save_dir, inputs.get('filename', '?'))}")
    elif tool_name == "create_calendar_event":
        print(f"   Event : {inputs.get('title')} on {inputs.get('date')}")
    else:
        print(f"   Input : {json.dumps(inputs, indent=4)}")

    while True:
        answer = input("   Approve? [y/N] ").strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no", ""):
            return False
        print("   Please type y or n.")


TOOL_SPINNER_LABELS = {
    "find_outdoor_destination": "🔍 Searching for destination options...",
    "get_weather": "🌤️  Fetching weather forecast...",
    "estimate_drive_time": "🚗 Estimating drive time...",
    "build_itinerary": "📋 Building your itinerary...",
    "create_calendar_event": "📅 Adding to Google Calendar...",
    "save_itinerary_locally": "💾 Saving itinerary to disk...",
}


# ── Main agent loop ───────────────────────────────────────────────────────────

class AdventureCalendarAgent:
    def __init__(
        self,
        model: str = "api-gpt-oss-120b",
        system_prompt: str = SYSTEM_PROMPT,
        require_confirmation: bool = True,
        verbose: bool = False,
    ):
        self.client = OpenAI(
            base_url=os.environ.get("TRITON_BASE_URL", "https://tritonai-api.ucsd.edu/v1"),
            api_key=os.environ["TRITON_API_KEY"],
        )
        self.model = model
        self.system_prompt = system_prompt
        self.require_confirmation = require_confirmation
        self.verbose = verbose
        self.messages: list[dict] = []
        self.last_itinerary_text: str | None = None

    _NARRATION_HINTS = [
        "[find_outdoor_destination",
        "[get_weather",
        "[estimate_drive_time",
        "[build_itinerary",
        "[save_itinerary_locally",
        "[create_calendar_event",
        "<tool_call>",
        "<function_call>",
        "as a text-based ai",
        "i cannot access the filesystem",
        "i can't access the filesystem",
        "i cannot actually save",
        "copy and paste the text",
    ]

    def _looks_like_narrated_tool_call(self, text: str) -> bool:
        if not text:
            return False
        lower_text = text.lower()
        return any(hint.lower() in lower_text for hint in self._NARRATION_HINTS)

    def _looks_like_save_request(self, text: str) -> bool:
        t = text.lower()
        return any(x in t for x in ["save", "save it", "save this", "save itinerary"])

    def _looks_like_calendar_request(self, text: str) -> bool:
        t = text.lower()
        return any(x in t for x in ["calendar", "add to calendar", "schedule it"])

    def _force_specific_tool_if_needed(self, user_message: str):
        """
        For demo reliability: force only critical write tools.
        Do NOT force search/weather/drive tools, because that can cause loops.
        """
        if self._looks_like_save_request(user_message):
            return {
                "type": "function",
                "function": {"name": "save_itinerary_locally"},
            }

        if self._looks_like_calendar_request(user_message):
            return {
                "type": "function",
                "function": {"name": "create_calendar_event"},
            }

        return None

    def _make_fallback_itinerary_text(self) -> str:
        """
        If no build_itinerary tool result was captured, save the last assistant plan text.
        """
        for msg in reversed(self.messages):
            if msg.get("role") == "assistant":
                content = msg.get("content") or ""
                if content.strip():
                    return content.strip()

        return "# Adventure Itinerary\n\nNo itinerary content was available."

    def chat(self, user_message: str) -> str:
        try:
            check_input(user_message)
        except GuardrailViolation as exc:
            return f"⛔ I can't help with that: {exc}"

        self.messages.append({"role": "user", "content": user_message})

        narration_retry = False
        turn_tool_calls_seen = set()
        tool_steps = 0
        max_tool_steps = 6

        while True:
            forced_write_tool = self._force_specific_tool_if_needed(user_message)

            if narration_retry:
                tool_choice = "required"
            elif forced_write_tool:
                tool_choice = forced_write_tool
            else:
                tool_choice = "auto"

            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": self.system_prompt}] + self.messages,
                tools=TOOLS,
                tool_choice=tool_choice,
                max_tokens=4096,
            )

            message = response.choices[0].message
            finish_reason = response.choices[0].finish_reason

            if self.verbose:
                print(
                    f"\n[DEBUG] finish_reason={finish_reason}, "
                    f"tool_calls={bool(message.tool_calls)}"
                )

            assistant_turn: dict = {"role": "assistant", "content": message.content or ""}

            if message.tool_calls:
                assistant_turn["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in message.tool_calls
                ]

            self.messages.append(assistant_turn)

            if not message.tool_calls:
                content = message.content or ""

                if self._looks_like_narrated_tool_call(content):
                    if self.verbose:
                        print("[DEBUG] Model narrated tool behavior — retrying with required.")
                    self.messages.pop()
                    narration_retry = True
                    continue

                try:
                    check_output(content)
                except GuardrailViolation as exc:
                    self.messages.pop()
                    return f"⛔ I can't show that plan: {exc}"

                return content

            narration_retry = False

            if tool_steps >= max_tool_steps:
                return (
                    "I’m having trouble completing the tool workflow cleanly. "
                    "Based on the information gathered so far, please choose a destination/date "
                    "or ask me to reset and try again."
                )

            for tc in message.tool_calls:
                tool_steps += 1
                tool_name = tc.function.name

                try:
                    tool_inputs = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    tool_inputs = {}

                # Make save robust for demo: if content is missing, save the latest itinerary/assistant text.
                if tool_name == "save_itinerary_locally":
                    if not tool_inputs.get("content"):
                        tool_inputs["content"] = self.last_itinerary_text or self._make_fallback_itinerary_text()

                    if not tool_inputs.get("filename"):
                        tool_inputs["filename"] = "adventure_itinerary.md"

                call_key = (tool_name, json.dumps(tool_inputs, sort_keys=True))

                # Prevent repeated calls across the whole user turn.
                if call_key in turn_tool_calls_seen:
                    if self.verbose:
                        print(f"[DEBUG] Skipping duplicate tool call: {tool_name}")

                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(
                                {
                                    "status": "skipped",
                                    "reason": "Duplicate tool call skipped. Use existing result instead.",
                                }
                            ),
                        }
                    )
                    continue

                turn_tool_calls_seen.add(call_key)

                # Additional demo guard: only one destination search per user turn.
                if (
                    tool_name == "find_outdoor_destination"
                    and sum(1 for name, _ in turn_tool_calls_seen if name == "find_outdoor_destination") > 1
                ):
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(
                                {
                                    "status": "skipped",
                                    "reason": "Destination search already completed this turn. Summarize current results instead.",
                                }
                            ),
                        }
                    )
                    continue

                # Additional demo guard: only one weather lookup per user turn.
                if (
                    tool_name == "get_weather"
                    and sum(1 for name, _ in turn_tool_calls_seen if name == "get_weather") > 1
                ):
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(
                                {
                                    "status": "skipped",
                                    "reason": "Weather lookup already completed this turn. Use existing result instead.",
                                }
                            ),
                        }
                    )
                    continue

                if self.verbose:
                    print(f"[TOOL] {tool_name}({json.dumps(tool_inputs)[:180]})")

                if self.require_confirmation and tool_name in CONFIRMATION_REQUIRED:
                    approved = ask_user_confirmation(tool_name, tool_inputs)

                    if not approved:
                        self.messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": json.dumps(
                                    {
                                        "status": "cancelled",
                                        "reason": "User declined — do not retry without asking again.",
                                    }
                                ),
                            }
                        )
                        continue

                label = TOOL_SPINNER_LABELS.get(tool_name, f"⚙️  Running {tool_name}...")
                print(f"\nAgent: {label}", flush=True)

                result = run_tool(tool_name, tool_inputs)

                if tool_name == "build_itinerary":
                    self.last_itinerary_text = result

                if self.verbose:
                    print(f"[RESULT] {result[:300]}")

                if tool_name == "save_itinerary_locally":
                    try:
                        r = json.loads(result)
                        if r.get("status") == "saved":
                            print(f"\n✅ Itinerary saved → {r['path']}")
                    except Exception:
                        pass

                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": result,
                    }
                )

            # After tools run, loop back once so model can summarize results.

    def reset(self):
        self.messages = []
        self.last_itinerary_text = None


# ── CLI entry point ───────────────────────────────────────────────────────────

def main():
    save_dir = None

    if "--save-dir" in sys.argv:
        idx = sys.argv.index("--save-dir")
        if idx + 1 < len(sys.argv):
            save_dir = sys.argv[idx + 1]
            os.environ["ITINERARY_SAVE_DIR"] = save_dir

    model = os.environ.get("AGENT_MODEL", "api-gpt-oss-120b")
    verbose = "--verbose" in sys.argv

    resolved_save_dir = save_dir or os.environ.get("ITINERARY_SAVE_DIR", "itineraries/")
    location_type = "(absolute path)" if os.path.isabs(resolved_save_dir) else "(relative to cwd)"

    print("🏕️  Adventure Calendar Agent")
    print(f"   Model     : {model}")
    print(f"   API       : {os.environ.get('TRITON_BASE_URL', 'https://tritonai-api.ucsd.edu/v1')}")
    print(f"   Prompt    : {Path(os.path.join(os.path.dirname(__file__), 'system_prompt.txt')).resolve()}")
    print(f"   Save dir  : {resolved_save_dir} {location_type}")
    print("   Commands  : 'quit' to exit  |  'reset' to start over  |  Ctrl+C to force quit")
    print("=" * 60)

    agent = AdventureCalendarAgent(model=model, verbose=verbose)

    while True:
        try:
            user_input = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye! Happy adventuring 🌄")
            break

        if not user_input:
            continue

        if user_input.lower() in ("quit", "exit", "q"):
            print("Goodbye! Happy adventuring 🌄")
            break

        if user_input.lower() == "reset":
            agent.reset()
            print("Conversation reset.")
            continue

        response = agent.chat(user_input)
        print(f"\nAgent: {response}")


if __name__ == "__main__":
    main()
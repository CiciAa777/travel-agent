"""
Save itinerary to disk — Tier 2 (CONFIRM) tool.

The agent layer enforces user confirmation before calling this.
Files land in SAVE_DIR (default: ./itineraries/, overridable via env var or CLI).
"""

from __future__ import annotations
import os
import re
import datetime

# Overridable via env var or --save-dir CLI flag
SAVE_DIR = os.environ.get("ITINERARY_SAVE_DIR", "itineraries")


def save_itinerary_locally(filename: str, content: str) -> dict:
    """
    Write *content* to SAVE_DIR/<filename>.

    Returns a dict with status, path, filename, bytes_written, saved_at.
    The agent is instructed to always surface `path` to the user.
    """
    # Re-read env var at call time so --save-dir CLI flag works
    save_dir = os.environ.get("ITINERARY_SAVE_DIR", SAVE_DIR)

    # Sanitise filename — strip path separators and special chars
    safe_name = re.sub(r"[^\w\-. ]", "_", os.path.basename(filename)).strip()
    if not safe_name:
        safe_name = f"itinerary_{datetime.date.today().isoformat()}"
    if not safe_name.endswith(".md"):
        safe_name += ".md"

    os.makedirs(save_dir, exist_ok=True)
    full_path = os.path.join(save_dir, safe_name)

    # Security: refuse writes outside save_dir
    save_dir_abs = os.path.realpath(save_dir)
    full_path_abs = os.path.realpath(full_path)
    if not full_path_abs.startswith(save_dir_abs):
        return {"status": "error", "message": "Path traversal detected — write refused."}

    # Validate content looks like real markdown, not a nested function call
    if content.strip().startswith("[") and "build_itinerary(" in content:
        return {
            "status": "error",
            "message": (
                "Content looks like an unevaluated function call. "
                "Call build_itinerary first, then pass its returned text here."
            ),
        }

    with open(full_path_abs, "w", encoding="utf-8") as f:
        f.write(content)

    return {
        "status": "saved",
        "path": full_path_abs,
        "filename": safe_name,
        "bytes_written": len(content.encode()),
        "saved_at": datetime.datetime.now().isoformat(),
    }
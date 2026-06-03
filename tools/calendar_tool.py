"""
Google Calendar tool.

Uses the Google Calendar API v3 via the google-auth + googleapiclient libraries.
Requires GOOGLE_CALENDAR_CREDENTIALS_FILE env var pointing to an OAuth2
credentials JSON (downloaded from Google Cloud Console).

If credentials are not available the function returns a mock success so the
agent can still be tested without a real Google account.
"""

from __future__ import annotations
import os
import json
import datetime


def create_calendar_event(
    title: str,
    date: str,
    start_time: str = "08:00",
    end_time: str = "18:00",
    description: str = "",
    location: str = "",
) -> dict:
    """
    Create a Google Calendar event for the trip.
    Requires user confirmation before calling (enforced by agent layer).

    Returns a dict with 'status', 'event_id', and 'event_link'.
    """
    creds_file = os.environ.get("GOOGLE_CALENDAR_CREDENTIALS_FILE")
    if not creds_file or not os.path.exists(creds_file):
        return _mock_event(title, date, start_time, end_time, description, location)

    try:
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from google.auth.transport.requests import Request
    except ImportError:
        return {
            "status": "error",
            "message": "google-api-python-client not installed. Run: pip install google-api-python-client google-auth-oauthlib",
        }

    SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
    token_path = "token.json"
    creds = None

    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(creds_file, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(token_path, "w") as f:
            f.write(creds.to_json())

    service = build("calendar", "v3", credentials=creds)

    event_body = {
        "summary": title,
        "location": location,
        "description": description,
        "start": {"dateTime": f"{date}T{start_time}:00", "timeZone": "America/Los_Angeles"},
        "end": {"dateTime": f"{date}T{end_time}:00", "timeZone": "America/Los_Angeles"},
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "email", "minutes": 24 * 60},
                {"method": "popup", "minutes": 60},
            ],
        },
    }

    event = service.events().insert(calendarId="primary", body=event_body).execute()

    return {
        "status": "created",
        "event_id": event.get("id"),
        "event_link": event.get("htmlLink"),
        "title": title,
        "date": date,
        "start_time": start_time,
        "end_time": end_time,
    }


def _mock_event(title, date, start_time, end_time, description, location) -> dict:
    """Return a mock success when Google credentials are not configured."""
    mock_id = f"mock_{title[:8].replace(' ', '_')}_{date}"
    return {
        "status": "created (mock – no Google credentials configured)",
        "event_id": mock_id,
        "event_link": "https://calendar.google.com (mock)",
        "title": title,
        "date": date,
        "start_time": start_time,
        "end_time": end_time,
        "note": "Set GOOGLE_CALENDAR_CREDENTIALS_FILE to enable real Google Calendar integration.",
    }

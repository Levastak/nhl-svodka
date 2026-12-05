"""Decide whether the running channel pulse should back up a missed site collection."""

from datetime import datetime, time, timedelta, timezone
import json
import sys
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")


def collection_due(data, now):
    local = now.astimezone(MSK)
    fetch = data.get("fetch") or {}
    fetched_at = datetime.fromisoformat(fetch["t"]) if fetch.get("t") else None
    if time(9, 0) <= local.time() < time(11, 30) and not (
        fetch.get("mode") == "am" and fetched_at
        and fetched_at.astimezone(MSK).date() == local.date()
        and fetched_at.astimezone(MSK).time() >= time(8, 30)
    ):
        return "am"

    next_games = [datetime.fromisoformat(g["start"]) for g in data.get("upcoming", [])]
    if not next_games:
        return None
    if time(10, 8) <= local.time() < time(12, 0) and fetched_at and (
        fetched_at.astimezone(MSK).date() == local.date() and "model" in fetch.get("ok", [])
    ):
        status = data.get("results_status") or {}
        slate = set(status.get("scheduled_ids") or [])
        model_needed = any(not g.get("pick_side") and datetime.fromisoformat(g["start"]) > now
                           for g in data.get("upcoming", []))
        if status.get("date") == data.get("results_date") and slate and slate == set(status.get("finished_ids") or []) and model_needed:
            return "auto"

    first = min(next_games)
    open_at = first - timedelta(minutes=65)
    if open_at <= now < max(next_games) - timedelta(minutes=10) and not (
        fetch.get("mode") == "pm" and fetched_at and fetched_at >= first - timedelta(hours=2)
        and "model" in fetch.get("ok", [])
    ):
        return "pm"
    return None


if __name__ == "__main__":
    print(collection_due(json.load(sys.stdin), datetime.now(timezone.utc)) or "")

"""Read-only briefing for the NHL editor. Writes neither the queue nor the log."""
import argparse
import datetime as dt
import json
from pathlib import Path
import re

from news_candidates import active_news_queue, build_candidates
from news_rules import FEED_GAP, published_news_times

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("id", "source", "kind", "time", "title", "summary")
OFFICIAL = {"NHL.com", "NHL", "ESPN", "AP"}
SIGNAL = re.compile(
    r"season debut|first game (?:back|since)|week.to.week|day.to.day|"
    r"return(?:s|ed|ing)? (?:from|after|to)|activat\w*|surg(?:ery|ical)|"
    r"out (?:for|at least|indefinitely)|injured reserve|"
    r"\btrade[ds]?\b|\bsuspension\b|\bsuspended\b|"
    r"\b(?:franchise|league|nhl|career) record\b|\bmilestone\b|\bhat[- ]trick\b|"
    r"\b(?:win|winning) streak\b|\brecall(?:s|ed)?\b|\bcommissioner\b",
    re.IGNORECASE,
)


def read_json(root, path):
    with (root / path).open(encoding="utf-8") as file:
        return json.load(file)


def timestamp(value):
    if not value:
        return None
    try:
        result = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return result if result.tzinfo else None


def fresh_rows(feed, data, queue, state, now, hours):
    posted = state.get("posted") or {}
    used_ids = {item["id"] for item in queue} | {
        key.removeprefix("feed:") for key in posted if key.startswith("feed:")
    }
    used_urls = {item["url"] for item in queue + (data.get("news") or []) if item.get("url")} | {
        key.removeprefix("news:") for key in posted if key.startswith("news:")
    }
    cutoff = now - dt.timedelta(hours=hours)
    rows = []
    for item in feed:
        if item["id"] in used_ids or item.get("url") in used_urls:
            continue
        published = timestamp(item.get("time"))
        # Undated items remain visible for verification, rather than silently disappearing.
        if published is None or published >= cutoff:
            rows.append(item)
    return rows


def compact_row(item, tier=None, summary_limit=160):
    row = {k: item[k] for k in FIELDS if item.get(k)}
    if not summary_limit:
        row.pop("summary", None)
    elif "summary" in row:
        summary = " ".join(row["summary"].split())
        row["summary"] = summary if len(summary) <= summary_limit else summary[:summary_limit] + "…"
    if tier is not None:
        row["tier"] = tier
    return row


def extra_rank(item):
    return (item.get("source") in OFFICIAL, "-video-" not in item["id"],
            timestamp(item.get("time")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))


def make_brief(data, names, feed, queue, state, stories, now, feed_time):
    classic = build_candidates(data, names, feed, queue, state, stories, now)
    primary = [compact_row(item, item["tier"]) for item in classic["candidates"]]
    exclude = {item["id"] for item in primary}
    remaining = [item for item in fresh_rows(feed, data, queue, state, now, 18)
                 if item["id"] not in exclude]
    likely = [item for item in remaining
              if SIGNAL.search(f"{item.get('title', '')} {item.get('summary', '')}")]
    likely.sort(key=extra_rank, reverse=True)
    extra = [compact_row(item, summary_limit=95) for item in likely[:8]]
    # No legacy candidates does not imply the fallback or the rest of the feed are empty.
    posted = state.get("posted") or {}
    pending = [{"id": item["id"], "ready": ready.isoformat()}
               for item, ready in active_news_queue(queue, posted, now)]
    news_times = published_news_times(posted)
    last_news = max(news_times, default=None)
    last_post = timestamp(state.get("last_post"))
    next_allowed = max(
        [now] + ([last_news + dt.timedelta(minutes=FEED_GAP)] if last_news else [])
        + ([last_post + dt.timedelta(minutes=20)] if last_post else [])
    )
    return {
        **{k: classic[k] for k in ("t", "cap", "posted_today", "urgent_posted_today", "queued_not_posted",
                                   "slots_left", "msk_now", "recent_titles", "morning_site_news")},
        "shortlist_status": classic["status"],
        "feed_updated": feed_time,
        "earliest_after_sent_posts": next_allowed.isoformat(),
        "pending_telegram": pending,
        "candidates": primary,
        "additional_leads": extra,
        "outside_shortlist": len(remaining),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scan", type=int, choices=(4, 18), metavar="HOURS",
                      help="show all unposted feed headlines in the last 4 or 18 hours")
    mode.add_argument("--article", metavar="ID", help="show the complete cached source for this ID")
    args = parser.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    feed = read_json(ROOT, "tg/feed.json")
    rows = feed["items"]
    if args.article:
        item = next((item for item in rows if item["id"] == args.article), None)
        if item is None:
            parser.error("ID not found in the feed")
        result = {k: item.get(k) for k in (*FIELDS, "body", "url", "image", "tags")}
    else:
        data = read_json(ROOT, "site/data.json")
        queue = read_json(ROOT, "tg/news_queue.json")["items"]
        state = read_json(ROOT, "tg/state.json")
        if args.scan:
            result = [compact_row(item, summary_limit=0) for item in
                      fresh_rows(rows, data, queue, state, now, args.scan)]
        else:
            result = make_brief(
                data, read_json(ROOT, "site/names_ru.json"), rows, queue, state,
                read_json(ROOT, "site/stories.json"), now, feed.get("t"),
            )
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()

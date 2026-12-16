"""One Telegram news budget for the editorial queue and the site's lead story."""

from datetime import datetime

FEED_CAP = 10
FEED_GAP = 75
NEWS_PREFIXES = ("feed:", "news:")


def published_news_times(posted, excluded_keys=()):
    return [datetime.fromisoformat(t.replace("Z", "+00:00"))
            for key, t in posted.items() if key.startswith(NEWS_PREFIXES) and key not in excluded_keys]

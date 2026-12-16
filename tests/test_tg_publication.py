"""Publication rules exercised through the bot's automatic posting path, offline."""

import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tg
from news_candidates import build_candidates


class PublicationRules(unittest.TestCase):
    def test_news_missing_photo_is_not_sent(self):
        with patch.object(tg, "_call") as api:
            with self.assertRaisesRegex(ValueError, "нужно фото"):
                tg.send(1, "Новость", require_photo=True)
            api.assert_not_called()

    def test_news_rejected_photo_does_not_fall_back_to_text(self):
        with patch.object(tg, "_call", side_effect=RuntimeError("failed to get HTTP URL content")) as api:
            with self.assertRaisesRegex(RuntimeError, "failed to get HTTP URL content"):
                tg.send(1, "Новость", photo_url="https://example.com/news.jpg", require_photo=True)
            self.assertEqual(api.call_count, 1)
            self.assertEqual(api.call_args.args[0], "sendPhoto")

    def run_news_recard(self, text, media_error=False):
        key = "feed:existing"
        photo = "https://example.com/replacement.jpg"
        item = {"key": key, "text": text, "photo": photo,
                "due": dt.datetime(2026, 10, 30, 10, tzinfo=dt.timezone.utc)}
        calls = []

        def api(method, fields, files=None):
            calls.append((method, fields))
            if media_error and method == "editMessageMedia":
                raise RuntimeError("message is a text post")
            return True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site, queue = root / "site", root / "tg"
            site.mkdir()
            queue.mkdir()
            for filename, data in {"state.json": {"posted": {key: "2026-10-30T10:00:00Z"},
                                                   "messages": {key: [296]}},
                                   "config.json": {"chat_id": 1}, "feed.json": {"items": []}}.items():
                (queue / filename).write_text(json.dumps(data), encoding="utf-8")
            with patch.object(tg, "SITE", str(site)), patch.object(tg, "TG", str(queue)), \
                    patch.object(tg, "LOG", {"ok": [], "fail": []}), \
                    patch.object(tg, "build", return_value=[item]), patch.object(tg, "_call", side_effect=api):
                tg.main("recard", key)
                self.assertEqual(tg.LOG["fail"], [])
        return calls

    def test_news_recard_replaces_photo_on_same_message(self):
        calls = self.run_news_recard("<b>Existing caption</b>")
        self.assertEqual([method for method, _ in calls], ["editMessageMedia"])
        fields = calls[0][1]
        self.assertEqual(fields["message_id"], 296)
        self.assertEqual(fields["media"]["media"], "https://example.com/replacement.jpg")
        self.assertEqual(fields["media"]["caption"], "<b>Existing caption</b>")

    def test_long_news_recard_changes_preview_without_exceeding_caption_limit(self):
        calls = self.run_news_recard("x" * 1100)
        self.assertEqual([method for method, _ in calls], ["editMessageText"])
        self.assertEqual(calls[0][1]["link_preview_options"]["url"], "https://example.com/replacement.jpg")

    def test_news_recard_can_update_existing_text_fallback(self):
        calls = self.run_news_recard("Existing text", media_error=True)
        self.assertEqual([method for method, _ in calls], ["editMessageMedia", "editMessageText"])
        self.assertTrue(all(fields["message_id"] == 296 for _, fields in calls))

    def run_auto(self, local_time, key="feed:new", gap_minutes=60, posted=None, hot=False,
                 urgent=False):
        now = dt.datetime.fromisoformat(local_time).astimezone(dt.timezone.utc)

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.replace(tzinfo=None)

        item = {"key": key, "due": now - dt.timedelta(hours=1),
                "expires": now + dt.timedelta(hours=1), "text": "Проверяемый пост", "hot": hot, "urgent": urgent}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site, queue = root / "site", root / "tg"
            site.mkdir()
            queue.mkdir()
            state = {"posted": posted or {}, "messages": {},
                     "last_post": (now - dt.timedelta(minutes=gap_minutes)).isoformat()}
            for filename, data in {"state.json": state, "config.json": {"chat_id": 1},
                                   "feed.json": {"t": now.isoformat(), "items": []}}.items():
                (queue / filename).write_text(json.dumps(data), encoding="utf-8")
            with patch.object(tg, "SITE", str(site)), patch.object(tg, "TG", str(queue)), \
                    patch.object(tg, "LOG", {"ok": [], "fail": []}), \
                    patch.object(tg.dt, "datetime", Clock), \
                    patch.object(tg, "build", return_value=[item]), \
                    patch.object(tg, "inbox"), patch.object(tg, "apply_edits"), \
                    patch.object(tg, "send", return_value=[123]) as send:
                tg.main("auto")
                after = json.loads((queue / "state.json").read_text())
                return send.call_count, after

    def test_news_can_go_out_overnight(self):
        for time in ["2026-10-18T23:00:00+03:00", "2026-10-19T00:30:00+03:00",
                     "2026-10-19T07:59:59+03:00"]:
            with self.subTest(time=time):
                calls, state = self.run_auto(time)
                self.assertEqual(calls, 1)
                self.assertIn("feed:new", state["posted"])

    def test_news_allowed_at_daytime_boundaries(self):
        for time in ["2026-10-19T08:00:00+03:00", "2026-10-18T22:59:59+03:00"]:
            with self.subTest(time=time):
                calls, state = self.run_auto(time)
                self.assertEqual(calls, 1)
                self.assertIn("feed:new", state["posted"])

    def test_final_post_respects_same_twenty_minute_gap(self):
        calls, state = self.run_auto("2026-10-18T23:45:00+03:00", key="final:today", gap_minutes=19)
        self.assertEqual(calls, 0)
        self.assertNotIn("final:today", state["posted"])
        calls, state = self.run_auto("2026-10-18T23:45:00+03:00", key="final:today", gap_minutes=20)
        self.assertEqual(calls, 1)

    def test_hot_news_does_not_bypass_daily_cap(self):
        start = dt.datetime(2026, 10, 18, tzinfo=dt.timezone.utc)
        posted = {f"feed:{i}": (start + dt.timedelta(minutes=75 * i)).isoformat() for i in range(9)}
        calls, state = self.run_auto("2026-10-18T19:00:00+03:00", posted=posted, hot=True)
        self.assertEqual(calls, 1)
        self.assertEqual(len(state["posted"]), 10)

        calls, state = self.run_auto("2026-10-18T20:15:00+03:00", key="feed:next",
                                     posted=state["posted"], hot=True)
        self.assertEqual(calls, 0)
        self.assertEqual(len(state["posted"]), 10)

    def test_hot_news_does_not_bypass_seventy_five_minute_gap(self):
        posted = {"feed:previous": "2026-10-18T14:00:00Z"}
        calls, state = self.run_auto("2026-10-18T18:14:00+03:00", posted=posted, hot=True)
        self.assertEqual(calls, 0)
        calls, state = self.run_auto("2026-10-18T18:15:00+03:00", posted=posted, hot=True)
        self.assertEqual(calls, 1)

    def test_urgent_news_bypasses_daily_cap_and_respects_news_gap(self):
        start = dt.datetime(2026, 10, 18, 3, 45, tzinfo=dt.timezone.utc)
        posted = {f"feed:{i}": (start + dt.timedelta(minutes=75 * i)).isoformat() for i in range(10)}
        calls, _ = self.run_auto("2026-10-18T19:14:00+03:00", posted=posted, urgent=True)
        self.assertEqual(calls, 0)
        calls, state = self.run_auto("2026-10-18T19:15:00+03:00", posted=posted, urgent=True)
        self.assertEqual(calls, 1)
        self.assertEqual(state["urgent_news"], ["feed:new"])

    def test_urgent_news_does_not_use_regular_slots(self):
        now = dt.datetime.fromisoformat("2026-10-18T19:00:00+03:00")
        posted = {"feed:urgent": (now - dt.timedelta(hours=2)).isoformat()}
        queue = [{"id": "pending", "ready": now.isoformat(), "urgent": True}]
        brief = build_candidates({}, {}, [], queue, {"posted": posted, "urgent_news": list(posted)}, [], now)
        self.assertEqual(brief["posted_today"], 1)
        self.assertEqual(brief["urgent_posted_today"], 1)
        self.assertEqual(brief["queued_not_posted"], 1)
        self.assertEqual(brief["slots_left"], 10)

    def test_site_lead_and_editorial_queue_share_daily_cap(self):
        start = dt.datetime(2026, 10, 18, tzinfo=dt.timezone.utc)
        posted = {f"feed:{i}": (start + dt.timedelta(minutes=75 * i)).isoformat() for i in range(10)}
        calls, _ = self.run_auto("2026-10-18T19:00:00+03:00", key="news:site-lead", posted=posted)
        self.assertEqual(calls, 0)
        posted["news:site-lead"] = posted.pop("feed:9")
        calls, _ = self.run_auto("2026-10-18T19:00:00+03:00", posted=posted)
        self.assertEqual(calls, 0)

    def test_site_lead_starts_the_same_seventy_five_minute_gap(self):
        posted = {"news:site-lead": "2026-10-18T14:00:00Z"}
        calls, _ = self.run_auto("2026-10-18T18:14:00+03:00", posted=posted, hot=True)
        self.assertEqual(calls, 0)
        calls, _ = self.run_auto("2026-10-18T18:15:00+03:00", posted=posted, hot=True)
        self.assertEqual(calls, 1)

    def test_match_report_respects_global_gap_even_at_night(self):
        for gap, expected in [(19, 0), (20, 1)]:
            calls, _ = self.run_auto("2026-11-18T03:00:00+03:00", key="result:2026020342", gap_minutes=gap)
            self.assertEqual(calls, expected)

    def test_recent_comeback_uses_goal_order_and_expires(self):
        names = tg.Names()
        game = {"id": 2026020342, "date": "2026-11-17", "home": "VGK", "away": "DAL",
                "hs": 3, "as": 4, "end": "OT", "collected_at": "2026-11-18T06:00:00Z",
                "goals": [["Karlsson", "VGK", "ev", 2, "00:40"],
                          ["Karlsson", "VGK", "ev", 3, "10:27"],
                          ["Lundkvist", "DAL", "ev", 3, "10:59"],
                          ["Howden", "VGK", "ev", 3, "12:43"],
                          ["Johnston", "DAL", "ev", 3, "18:42"],
                          ["Rantanen", "DAL", "ev", 3, "19:55"],
                          ["Heiskanen", "DAL", "ev", 4, "03:36"]]}
        archive = {"games": [game]}
        now = dt.datetime.fromisoformat("2026-11-18T06:05:00+00:00")
        post, = tg.recent_match_posts(archive, names, now)
        self.assertEqual(post["key"], "result:2026020342")
        self.assertIn("«Вегас» — «Даллас» 3:4", post["text"])
        self.assertIn("Рантанен сравнял счёт за 5 секунд", post["text"])
        self.assertIn("Хейсканен в овертайме", post["text"])
        self.assertIsNone(post["video"])
        self.assertEqual(post["specs"][0]["kind"], "scores")
        game["goal_clips"] = {"3:18:42": 11, "3:19:55": 12, "4:03:36": 13}
        with_video, = tg.recent_match_posts(archive, names, now)
        self.assertEqual(with_video["video"]["clips"], [{"id": 11}, {"id": 12}, {"id": 13}])
        self.assertEqual(list(tg.recent_match_posts(archive, names, now + dt.timedelta(hours=2))), [])
        game["goals"].pop()
        self.assertEqual(list(tg.recent_match_posts(archive, names, now)), [])

    def test_ordinary_win_does_not_make_a_match_report(self):
        game = {"home": "VGK", "away": "DAL", "hs": 2, "as": 1,
                "goals": [["Karlsson", "VGK", "ev", 1, "12:10"],
                          ["Howden", "VGK", "ev", 2, "01:34"],
                          ["Rantanen", "DAL", "ev", 3, "10:00"]]}
        self.assertIsNone(tg.match_report(game, tg.Names()))


if __name__ == "__main__":
    unittest.main()

"""Regression cases for late collection, missing starters and feed refreshes."""

import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from collection_due import collection_due
import fetch
import media
import texts


def game(game_id, day, start):
    return {"id": game_id, "date": day, "start": start, "home": "NSH", "away": "OTT",
            "goalies": ["Linus Ullmark (не подтв.)", "Juuse Saros (подтв.)"],
            "odds": {"home": 1.8, "away": 2.1, "over": 1.9, "under": 1.95, "total": 6.5}}


def model_input(m):
    return {"id": m["id"], "p_home": .65, "p_away": .35, "p_over": .55, "p_under": .45,
            "lam_home": 3.6, "lam_away": 2.8, "exp_total": 6.5,
            "verdict": {"fav": "home", "total": {"side": "over", "line": 6.5}}}


class CollectionRegressions(unittest.TestCase):
    def test_late_fallback_only_writes_future_forecasts(self):
        started = game(1, "2026-11-30", "2026-11-30T18:00:00Z")
        pending = game(2, "2026-11-30", "2026-11-30T23:00:00Z")
        pending["away"] = "WSH"
        original_tab = ["Опубликованный до игры разбор"]
        data = {"results_date": "2026-11-29", "upcoming_date": "2026-11-30",
                "upcoming": [started, pending], "model_tab": {"games": {"1": original_tab[:]}}}
        with patch.object(texts, "now", return_value=dt.datetime.fromisoformat("2026-11-30T19:44:00Z")), \
                patch.object(texts, "factors", return_value=[]), \
                patch.object(texts, "model_paras", return_value=["Разбор будущей игры"]):
            self.assertTrue(texts.fallback(data, {"games": [model_input(started), model_input(pending)]}, {}, {}))
            texts.journal_add(data, started, model_input(started), "2026-11-30")
        self.assertNotIn("pick_side", started)
        self.assertEqual(pending["pick_side"], "home")
        self.assertEqual(data["model_tab"]["games"]["1"], original_tab)
        self.assertEqual({row["away"] for row in data["journal"]}, {"WSH"})

    def test_rematch_and_team_goalie_estimate_use_distinct_inputs(self):
        first = game(2026020442, "2026-12-01", "2026-12-02T03:00:00Z")
        rematch = game(2026020457, "2026-12-03", "2026-12-04T03:00:00Z")
        data = {"upcoming_date": first["date"], "upcoming": [first], "week": [first, rematch],
                "goalies": [{"team": "OTT", "name": "Linus Ullmark", "gp": 12, "sv": .91},
                            {"team": "OTT", "name": "Leevi Merilainen", "gp": 9, "sv": .88}]}
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "archive.json"
            archive.write_text('{"games":[]}')
            inputs = Path(directory) / "data.json"

            def evaluate():
                inputs.write_text(json.dumps(data))
                output = subprocess.check_output([sys.executable, str(ROOT / "scripts/model.py"),
                                                  str(archive), str(inputs), str(ROOT / "scripts/prior.json")])
                return json.loads(output)

            model = evaluate()
            self.assertEqual([x["id"] for x in model["horizon"]], [rematch["id"]])
            row = model["games"][0]
            self.assertEqual(row["goalie_away"]["basis"], "team")
            self.assertEqual(row["goalie_home"]["basis"], "starter")
            first["goalies"][0] = "не объявлен"
            self.assertEqual(evaluate()["games"][0]["p_away"], row["p_away"])
            first["goalies"][0] = "Linus Ullmark (подтв.)"
            self.assertEqual(evaluate()["games"][0]["goalie_away"]["basis"], "starter")

    def test_refresh_keeps_downloaded_article_and_counts_new_id(self):
        time = dt.datetime.now(dt.timezone.utc).isoformat()
        espn_url = "https://example.com/retained"
        old = {"id": "espn:1", "url": espn_url, "source": "ESPN", "time": time,
               "body": "Сохранённый текст", "title": "Original"}
        espn = [{"id": i, "headline": f"Title {i}", "published": time, "images": [{"url": espn_url}],
                 "links": {"web": {"href": espn_url if i == 1 else "https://example.com/new"}}} for i in (1, 2)]
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "feed.json"
            queue.write_text(json.dumps({"items": [old]}))
            log = {"ok": [], "fail": []}
            with patch.object(media, "TG", directory), patch.object(media, "RSS", []), \
                    patch.object(media, "_get", side_effect=[{"items": []}, {"articles": espn}]), \
                    patch.object(media, "_og", return_value=None) as enrich:
                media.feed(log)
            self.assertEqual(enrich.call_count, 1)
            rows = {x["id"]: x for x in json.loads(queue.read_text())["items"]}
            self.assertEqual(rows["espn:1"]["body"], old["body"])
            self.assertIn("новых 1", log["ok"][0])

    def test_pm_backup_uses_next_kickoff_and_respects_fresh_run(self):
        start = "2026-11-30T18:00:00Z"
        data = {"upcoming": [game(1, "2026-11-30", start)], "fetch": {"mode": "am", "t": "2026-11-30T06:00:00Z"}}
        self.assertIsNone(collection_due(data, dt.datetime.fromisoformat("2026-11-30T16:50:00Z")))
        at = dt.datetime.fromisoformat("2026-11-30T17:00:00Z")
        self.assertEqual(collection_due(data, at), "pm")
        self.assertIsNone(collection_due(data, dt.datetime.fromisoformat(start)))
        data["fetch"] = {"mode": "pm", "t": "2026-11-30T16:56:00Z", "ok": ["model"]}
        self.assertIsNone(collection_due(data, at))

    def test_backup_catches_missing_morning_collection(self):
        at = dt.datetime.fromisoformat("2026-12-05T06:09:00Z")
        data = {"fetch": {"mode": "am", "t": "2026-12-05T00:28:00Z"}}
        self.assertEqual(collection_due(data, at), "am")
        data["fetch"]["t"] = "2026-12-05T05:51:00Z"
        self.assertIsNone(collection_due(data, at))

    def test_refreshing_one_club_preserves_other_clubs(self):
        player = {"team": "VAN", "name": "Vancouver player", "pts": 0, "g": 0, "a": 0}
        other = {"team": "BUF", "name": "Buffalo player", "pts": 0, "g": 0, "a": 0}
        data = {"skaters": [player, other], "goalies": [{"team": "BUF"}]}
        updated = dict(player, gp=30)
        with patch.object(fetch, "club_stats", return_value=([updated], [{"team": "VAN"}], {1: player["name"]})):
            fetch.refresh_player_stats(data, {"VAN"})
        self.assertEqual(data["skaters"], [other, updated])
        self.assertEqual({x["team"] for x in data["goalies"]}, {"BUF", "VAN"})

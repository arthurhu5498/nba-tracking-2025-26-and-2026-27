from contextlib import redirect_stdout
import io
import json
import sys
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import download_hawks_tracking_plays as archive


GAME = {"game_id": "0022500014", "game_date": "2026-01-19", "matchup": "MIL @ ATL"}


def response(side, key):
    row = {"game_id": GAME["game_id"], "date": GAME["game_date"], "an": 11, "def_ft": None,
           "shooter": 1, "period": 1, "made": True,
           "offense": "ATL" if side == "offense" else "MIL",
           "defense": "MIL" if side == "offense" else "ATL"}
    if key == "contested":
        row["hit"] = False
    return {"request": {"set": "00225", "who": "team", "team": "ATL", "hits": False,
                        "split": "all", "side": side, "key": key},
            "sample": 1, "total": 1, "hits": 0 if key == "contested" else None, "rows": [row]}


def fetch(client, cache, game, side, key):
    return {"url": archive.BASE + archive.route_for(game, side, key),
            "retrieved_utc": "2026-12-05T00:00:00Z", "response": response(side, key)}


class HawksTrackingPlaysTests(unittest.TestCase):
    def test_overlapping_queries_round_trip(self):
        with patch.object(archive, "fetch_query", side_effect=fetch):
            doc = archive.collect_game(GAME, None, None)
        self.assertEqual(len(doc["queries"]), 36)
        self.assertEqual(len(doc["records"]["shots"]), 2)
        self.assertIsNone(doc["records"]["shots"][0]["def_ft"])
        archive.verify_game(doc, GAME)
        doc["records"]["shots"][0]["def_ft"] = 0
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            archive.verify_game(doc, GAME)

    def test_rejects_truncation_and_wrong_game(self):
        body = response("offense", "x")
        body["total"] = body["sample"] = 201
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            archive.check_response(body, GAME, "offense", "x")
        body["total"] = body["sample"] = 1
        body["rows"][0]["game_id"] = "0022500623"
        with self.assertRaisesRegex(ValueError, "another game"):
            archive.check_response(body, GAME, "offense", "x")

    def test_retains_missing_opponent_but_rejects_wrong_team(self):
        body = response("offense", "bm")
        body["rows"][0]["defense"] = "nan"
        archive.check_response(body, GAME, "offense", "bm")
        self.assertEqual(body["rows"][0]["defense"], "nan")
        body["rows"][0]["defense"] = "HOU"
        with self.assertRaisesRegex(ValueError, "another game or side"):
            archive.check_response(body, GAME, "offense", "bm")

    def test_fresh_destination_uses_repository_inputs_and_verifies_offline(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source" / "2025-26"
            (source / "shot-location-fallback").mkdir(parents=True)
            (source / "hawks-recovery-inventory.csv").write_text(
                "game_id,game_date,matchup\n0022500014,2026-01-19,MIL @ ATL\n", encoding="utf-8")
            (source / "shot-location-fallback/public-pbp-shot-locations.csv").write_text(
                "gameId,actionNumber,team,playerId,period,shotResult\n0022500014,11,ATL,1,1,Made\n", encoding="utf-8")
            dest = root / "destination"
            with patch.object(archive, "DEFAULT_DATA", source.parent), redirect_stdout(io.StringIO()):
                with patch.object(archive, "fetch_query", side_effect=fetch):
                    archive.run(dest, root, False)
                with patch.object(archive.Client, "fetch", side_effect=AssertionError("Offline verification fetched data")):
                    archive.run(dest, root, True)
            report = json.loads((dest / "2025-26/courtsketch-tracking-plays/coverage.json").read_bytes())
            self.assertEqual(report["shot_crosscheck_totals"], {"nba_attempts": 1, "matched_attempts": 1})


if __name__ == "__main__":
    unittest.main()

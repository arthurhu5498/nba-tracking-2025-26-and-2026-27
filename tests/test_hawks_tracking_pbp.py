import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import download_hawks_tracking_pbp as importer


class HawksTrackingPbpTests(unittest.TestCase):
    def setUp(self):
        gid, date = "0022500014", "2026-01-19"
        self.entry = {"game_id": gid, "game_date": date, "matchup": "MIL @ ATL"}
        self.catalog = {"game_id": gid, "date": date, "away": "MIL", "home": "ATL",
                        "away_score": 112, "home_score": 110}
        self.box = {"gameCode": "20260119/MILATL"}
        self.teams = {}
        self.players = {}
        for i, (role, team, opponent) in enumerate([("away", "MIL", "ATL"), ("home", "ATL", "MIL")]):
            roster = []
            for pid in range(10 * i + 1, 10 * i + 6):
                roster.append({"personId": pid, "firstName": "Player", "familyName": str(pid),
                               "statistics": {"minutes": "20:00"}})
                line = {"team": team, "opp": opponent, "date": date,
                        "player": {"fga": 3, "off_poss": 25, "touches": 10}}
                self.players[pid] = ({gid: line}, {})
            roster.append({"personId": 99, "statistics": {"minutes": ""}})
            score = self.catalog[role + "_score"]
            self.box[role + "Team"] = {"teamTricode": team, "teamId": i + 1, "score": score, "players": roster}
            off = {"possessions": 99, "points": score, "drives": 40, "passes_sum": 205}
            defense = {**off, "points": self.catalog[("home" if i == 0 else "away") + "_score"]}
            game = {"game_id": gid, "date": date, "opp": opponent, "offense": off, "defense": defense}
            self.teams[team] = ({gid: game}, {})

    def build(self):
        return importer.game_document(self.entry, (self.catalog, {}), (self.box, {}), self.teams, self.players)

    def test_preserves_publisher_disagreements_and_skips_dnp(self):
        gid = self.entry["game_id"]
        self.teams["MIL"][0][gid]["offense"]["points"] = 111
        result = self.build()
        self.assertEqual(len(result["teams"]["MIL"]["players"]), 5)
        self.assertEqual(result["teams"]["MIL"]["offense"]["points"], 111)
        self.assertEqual(result["teams"]["ATL"]["defense"]["points"], 112)
        self.assertEqual(result["offense_vs_opponent_defense_differing_fields"], {"MIL": ["points"]})
        self.assertEqual(result["points_vs_score_differences"]["MIL"]["nba_score"], 112)

    def test_rejects_player_assigned_to_the_wrong_team(self):
        self.players[1][0][self.entry["game_id"]]["team"] = "ATL"
        with self.assertRaisesRegex(ValueError, "mismatched MIL player line"):
            self.build()

    def test_default_skips_complete_archive_and_repairs_only_missing_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            games = root / "2025-26/courtsketch-tracking-pbp/games"
            games.mkdir(parents=True)
            definitions = {"set": {"set": "00225"}, "fields": {"points": "Points"}, "definitions": "Tracking PBP"}
            (games.parent / "definitions.json").write_text(json.dumps(definitions))
            entries = [dict(self.entry, game_id=f"002250{i:04d}") for i in range(12)]
            inventory = root / "inventory.csv"
            with inventory.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=self.entry.keys())
                writer.writeheader()
                writer.writerows(entries)
            for entry in entries:
                doc = dict(self.build(), game_id=entry["game_id"])
                (games / (doc["game_id"] + ".json")).write_text(json.dumps(doc))

            with patch.object(importer, "INVENTORY", inventory), patch.object(importer, "fetch") as fetch:
                importer.collect(root, root / "cache", False)
                fetch.assert_not_called()
                target = games / (entries[-1]["game_id"] + ".json")
                target.unlink()
                existing = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in games.parent.rglob("*.json")}
                with patch.object(importer, "collect_games", return_value=[doc]) as collect_games:
                    importer.collect(root, root / "cache", False)
                    self.assertEqual(collect_games.call_args.args[0], [entries[-1]])
                self.assertEqual(json.loads(target.read_bytes()), doc)
                self.assertEqual(existing, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in existing})
                target.write_text("{}")
                with self.assertRaisesRegex(ValueError, "Invalid existing"):
                    importer.collect(root, root / "cache", False)
                fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from summarize_coverage import render


class CoverageTests(unittest.TestCase):
    def test_backfills_overlapping_sources_and_finals(self):
        def game(day, hoop, court, periods=4):
            return {"date": day, "periods": periods, "hoopology": hoop, "courtsketch": court}

        baseline = {"games": {"0022600001": game("2026-10-20", [1], [])}}
        nightly = {
            "scanned_through": "2026-10-23",
            "completed": {"0022600001": game("2026-10-20", [1, 2, 3], [2, 4])},
            "pending": {
                "0022600002": game("2026-10-21", [1, 2, 3, 4], [], 5),
                "0022600003": game("2026-10-22", [], []),
                "0022600004": {**game("2026-10-23", [], [], 0), "final": False},
                "0022700001": game("2027-10-20", [1], []),
            },
        }
        summary = render("2026-27", baseline, nightly)
        self.assertIn("**3** confirmed final games, **2**", summary)
        self.assertIn("| Hoopology | 2 | 7 |", summary)
        self.assertIn("| CourtSketch | 1 | 2 |", summary)
        self.assertIn("| Either source | 2 | 8 |", summary)
        self.assertIn("13 played periods including overtime, 5", summary)
        self.assertIn("2026-10-20 and 2026-10-21", summary)
        self.assertIn("awaiting final status for 1", summary)
        self.assertIn("| `0022600002` | OT1 |", summary)
        self.assertIn("| `0022600003` | Q1, Q2, Q3, Q4 |", summary)


if __name__ == "__main__":
    unittest.main()

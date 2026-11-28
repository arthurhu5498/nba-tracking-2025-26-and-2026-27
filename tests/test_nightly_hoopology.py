import datetime as dt
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import nightly_hoopology as nightly


GID = "0022600001"
BOUNDS = [{"period":p, "start_ms":150_000 + 90_000*(p-1), "end_ms":179_999 + 90_000*(p-1)}
          for p in range(1,5)]


class OfficialPeriodTests(unittest.TestCase):
    def test_stale_overtime_flag_and_real_overtime(self):
        def team(line, final):
            return {"score":final, "periods":[{"period":p,"score":s} for p,s in enumerate(line,1)]}
        # 0022600111 was labeled Final/OT even though the game ended 131–122 in Q4.
        game={"period":5,"homeTeam":team([22,35,45,29],131),"awayTeam":team([25,29,38,30],122)}
        self.assertEqual(nightly.hoop.final_period_count(game),4)
        for t in ("homeTeam","awayTeam"):
            game[t]["periods"].append({"period":5,"score":0})
        self.assertEqual(nightly.hoop.final_period_count(game),4)
        game={"period":4,"homeTeam":team([20,25,25,30,9],109),"awayTeam":team([25,25,25,25,5],105)}
        self.assertEqual(nightly.hoop.final_period_count(game),5)
        # An incomplete line score cannot overturn the final-game header.
        game["period"]=5
        game["homeTeam"]["periods"].pop()
        self.assertEqual(nightly.hoop.final_period_count(game),5)


class Replay:
    def __init__(self, ticks=()):
        self.ticks = set(ticks)
        self.windows = []
        self.fail_at = None
        self.available = True

    def hoop(self, route, query, allow_404=False):
        if query.get("check"):
            return 200, {"tracking":{GID:self.available}}
        if route != "play-replay":
            raise AssertionError(route)
        lo, hi = query["from"], query["to"]
        self.windows.append((lo,hi))
        if self.fail_at == lo:
            raise nightly.SourceDeferred("Rate limit",None)
        frames = [{"t":t,"f":{"ball":[0,0,0],"42":[0,0,0]}} for t in sorted(self.ticks) if lo<=t<=hi]
        if not frames:
            return 404, {"error":"No tracking for this stretch"}
        return 200, {"frames":frames}


class NightlyHoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.season = Path(self.temp.name)/"data/2026-27"
        self.cache = Path(self.temp.name)/"cache"
        self.info = {"game_id":GID,"final":True,"periods":4,"range_start_ms":0,"range_end_exclusive_ms":600000,
                     "game_period_bounds_ms":BOUNDS,"final_buzzer_ms":449999}

    def fetch(self, client, known=(), wanted=None):
        return nightly.fetch_hoop(GID,self.info,self.season,self.cache,known,wanted=wanted,client=client)

    def test_nba_schedule_and_unavailable_overtime_game_are_independent_of_hoopology(self):
        day = dt.date(2026,11,28)
        calls = []
        class NBA:
            def nba(self,path):
                calls.append(path)
                if path.startswith("/games?"):
                    return {"selectedDate":day.isoformat(),"gameCardFeed":{"modules":[{"cards":[{"cardData":{"gameId":GID}}]}]}}
                return {"game":{"gameId":GID,"gameCode":"20261128/AWAYHOME","period":5,"awayTeam":{"teamTricode":"NYK"},
                                "homeTeam":{"teamTricode":"ORL"},"gameStatus":3,"gameTimeUTC":"2026-11-28T13:00:00Z"}}
        self.assertEqual(nightly.discover(day,day,client=NBA()),{GID:"2026-11-28"})
        info = nightly.inspect_game(GID,client=NBA())
        self.assertTrue(info["final"])
        self.assertEqual(info["periods"],5)
        self.assertEqual(info["game_period_bounds_ms"],[])
        client = Replay()
        client.available = False
        self.assertEqual(nightly.fetch_hoop(GID,info,self.season,self.cache,(),client=client),set())

    def test_partial_full_game_followed_by_only_a_missing_period(self):
        client = Replay([150100,330100,420100])
        self.assertEqual(self.fetch(client),{1,3,4})
        base = self.season/"hoopology"/(GID+".windows.jsonl.gz")
        original = base.read_bytes()
        self.assertTrue((base.parent/"updates"/(GID+".json")).exists())
        client = Replay([240050])
        self.assertEqual(self.fetch(client),{1,2,3,4})
        self.assertEqual(client.windows,[(240000,269999)])
        supplement = nightly.supplemental_file(GID,2,self.season)
        with gzip.open(supplement,"rt") as f:
            self.assertEqual(json.loads(f.readline())["response"]["frames"][0]["t"],240050)
        self.assertEqual(base.read_bytes(),original)
        self.assertEqual(self.fetch(Replay()),{1,2,3,4})

    def test_sparse_prior_game_and_courtsketch_quarter_are_not_fetched_again(self):
        client = Replay([240100,420100])
        self.assertEqual(self.fetch(client,{1},wanted=[2,4]),{1,2,4})
        self.assertEqual(client.windows,[(240000,269999),(420000,449999)])

    def test_empty_period_retries_next_run_and_partial_progress_survives_quota(self):
        missing = Replay()
        self.assertEqual(self.fetch(missing,{1,3},wanted=[2]),{1,3})
        client = Replay([240200])
        client.fail_at = 420000
        with self.assertRaises(nightly.SourceDeferred) as raised:
            self.fetch(client,{1,3})
        self.assertEqual(raised.exception.periods,{1,2,3})
        self.assertEqual(nightly.stored_periods(GID,self.season,{1,3}),{1,2,3})
        retry = Replay([420200])
        self.assertEqual(self.fetch(retry,{1,3}),{1,2,3,4})
        self.assertEqual(retry.windows,[(420000,449999)])

    def test_blank_schedule_requires_an_explicit_zero_game_count(self):
        day=dt.date(2026,11,26)
        client=mock.Mock()
        page={"selectedDate":day.isoformat(),"gameCardFeed":{"modules":[]}}
        client.nba.return_value=page
        with self.assertRaisesRegex(ValueError,"confirmed an empty"):
            nightly.discover(day,day,client=client)
        page["allGamesInCurrentYear"]={"2026":{day.isoformat():0}}
        self.assertEqual(nightly.discover(day,day,client=client),{})

    def test_eligibility_failure_leaves_official_period_bounds_for_fallback(self):
        page={"game":{"gameId":GID,"gameCode":"20261120/TORDET","period":4,"awayTeam":{"teamTricode":"TOR"},
                      "homeTeam":{"teamTricode":"DET"},"gameStatus":3,"gameTimeUTC":"2026-11-21T00:00:00Z"},
              "playByPlay":{"actions":[{"period":1,"actionType":"period","subType":"start","timeActual":"2026-11-21T00:10:00Z"},
                                       {"period":1,"actionType":"period","subType":"end","timeActual":"2026-11-21T00:35:00Z"}]}}
        client=mock.Mock()
        client.nba.return_value=page
        info=nightly.inspect_game(GID,client=client)
        client.hoop.side_effect=nightly.SourceDeferred("quota")
        with self.assertRaises(nightly.SourceDeferred):
            nightly.fetch_hoop(GID,info,self.season,self.cache,(),client=client)
        self.assertTrue(info["final"])
        self.assertEqual([i["period"] for i in info["game_period_bounds_ms"]],[1])

    def test_quota_honors_retry_after(self):
        with mock.patch.object(nightly.time,"time",return_value=100):
            err=HTTPError("https://hoopologyviz.com/api/play-replay",429,"Rate limit",{"Retry-After":"90000"},None)
            with self.assertRaises(nightly.SourceDeferred) as caught:
                nightly.NightlyClient().on_http_error(err.url,err)
            self.assertEqual(caught.exception.retry_at,90100)
            fake=mock.Mock()
            fake.hoop.side_effect=caught.exception
            with self.assertRaises(nightly.SourceDeferred):
                self.fetch(fake)
            quiet=mock.Mock()
            with self.assertRaises(nightly.SourceDeferred):
                self.fetch(quiet)
            quiet.hoop.assert_not_called()


if __name__ == "__main__":
    unittest.main()

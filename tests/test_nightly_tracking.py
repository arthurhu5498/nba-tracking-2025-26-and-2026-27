import contextlib
from datetime import date
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import nightly_tracking as nightly


GAME = "0022600001"
NEW = "0022600002"
END = date(2026,11,28)


class NightlyTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.data = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))/"data"
        (self.data/"2026-27").mkdir(parents=True)
        self.official = self.stack.enter_context(patch.object(nightly.hoopology,"inspect_game"))
        self.official.return_value = {"periods":5,"season":"2026-27","final":True,"date":"2026-11-01"}
        self.schedule = self.stack.enter_context(patch.object(nightly.hoopology,"discover",return_value={}))
        self.hoop = self.stack.enter_context(patch.object(nightly.hoopology,"fetch_hoop"))
        self.cs = self.stack.enter_context(patch.object(nightly.courtsketch,"fetch_periods"))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def seed(self, periods):
        nightly.save(self.data/nightly.BASELINE,{"through":"2026-11-27","games":{
            GAME:{"date":"2026-11-01","periods":5,"hoopology":periods,"courtsketch":[]}}})

    def run_on(self, end=END):
        rc = nightly.run(self.data,end,85)
        return rc, json.loads((self.data/"nightly-tracking.json").read_text())

    def test_missing_quarter_and_overtime_use_fallback_then_retry_next_night(self):
        self.seed([1,2,4])
        self.hoop.side_effect=lambda gid,info,d,c,known,wanted:set(known)
        self.cs.return_value={3:"courtsketch-periods/"+GAME+"/Q3.zip"}
        rc,s=self.run_on()
        self.assertEqual(rc,0)
        self.assertEqual(self.cs.call_args.args[2],[3,5])
        self.assertEqual(s["pending"][GAME]["missing"],[5])
        self.cs.return_value={5:"courtsketch-periods/"+GAME+"/Q5.zip"}
        _,s=self.run_on(END+nightly.DAY)
        self.assertEqual(self.cs.call_args.args[2],[5])
        self.assertEqual(s["completed"][GAME]["courtsketch"],[3,5])
        self.assertFalse(s["pending"])
        self.run_on(END+2*nightly.DAY)
        self.assertEqual(self.hoop.call_count,2)

    def test_complete_hoop_game_skips_courtsketch(self):
        self.seed([])
        self.hoop.return_value={1,2,3,4,5}
        _,s=self.run_on()
        self.cs.assert_not_called()
        self.assertIn(GAME,s["completed"])

    def test_new_final_with_no_primary_all_periods_are_checked(self):
        self.seed([1,2,3,4,5])
        self.schedule.side_effect=lambda day,_:{NEW:day.isoformat()} if day==END else {}
        self.official.return_value.update(periods=4,date=END.isoformat())
        self.hoop.return_value=set()
        self.cs.return_value={}
        _,s=self.run_on()
        self.assertEqual(self.cs.call_args.args[2],[1,2,3,4])
        self.assertEqual(s["pending"][NEW]["missing"],[1,2,3,4])

    def test_courtsketch_quota_preserves_completed_period(self):
        self.seed([1,2])
        self.hoop.return_value={1,2}
        self.cs.side_effect=nightly.courtsketch.SourceDeferred("hourly quota",{3:"quarter.zip"})
        _,s=self.run_on()
        self.assertEqual(s["pending"][GAME]["missing"],[4,5])
        self.assertEqual(s["pending"][GAME]["courtsketch_files"],{"3":"quarter.zip"})

    def test_hoop_quota_still_checks_courtsketch(self):
        self.seed([1,2])
        self.hoop.side_effect=nightly.hoopology.SourceDeferred("rate limited")
        self.cs.return_value={3:"q3",4:"q4",5:"q5"}
        _,s=self.run_on()
        self.assertEqual(s["completed"][GAME]["courtsketch"],[3,4,5])

    def test_schedule_failure_is_retried_even_after_long_outage(self):
        self.seed([1,2,3,4,5])
        self.schedule.side_effect=lambda day,_: (_ for _ in ()).throw(OSError("unavailable")) if day==END else {}
        rc,s=self.run_on(END+4*nightly.DAY)
        self.assertEqual(rc,1)
        self.assertEqual(s["scanned_through"],"2026-11-27")
        self.schedule.side_effect=None
        _,s=self.run_on(END+5*nightly.DAY)
        self.assertIn(END,[c.args[0] for c in self.schedule.call_args_list[-6:]])
        self.assertEqual(s["scanned_through"],"2026-12-03")

    def test_scheduled_game_never_calls_tracking_sites(self):
        self.seed([1,2,3,4,5])
        self.schedule.side_effect=lambda day,_:{NEW:day.isoformat()} if day==END else {}
        self.official.return_value={"final":False}
        _,s=self.run_on()
        self.assertFalse(s["pending"][NEW]["final"])
        self.cs.assert_not_called()
        self.hoop.assert_not_called()

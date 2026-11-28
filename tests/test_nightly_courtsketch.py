"""Nightly fallback regression tests using the published replay schemas."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import nightly_courtsketch as nightly


GID = '0022600052'


def reply(obj):
    return json.dumps(obj).encode()


def http_error(code, message=b'', headers=None):
    return HTTPError('https://www.courtsketch.com', code, '', headers or {}, BytesIO(message))


def sample(stamp, ball=True, player=True):
    return reply({'t': [stamp], 'ball': [[1, 2, 3] if ball else None],
                  'players': {'123': [[3, 4] if player else None]}})


class Replay:
    def __init__(self):
        self.windows = []
        self.periods = [(1_000, 51_000), (61_000, 111_000)]
        self.data = {}
        self.game_status = 3

    def fetch(self, route):
        if route.startswith('https://www.nba.com/'):
            game = {'gameId': GID, 'gameStatus': self.game_status}
            return b'<script id="__NEXT_DATA__">'+reply({'props': {'pageProps': {'game': game}}})+b'</script>'
        if route.startswith('/tracking/game/'):
            plays = [{'p': i, 'type': 'rebound', 't': t}
                     for i, ends in enumerate(self.periods, 1) for t in ends]
            return reply({'index': {'game_id': GID, 'frames': {'first_ts': 900, 'last_ts': 140_000},
                                    'plays': plays}})
        params = parse_qs(urlsplit(route).query)
        start, end = int(params['t0'][0]), int(params['t1'][0])
        self.windows.append((start, end))
        value = self.data.get(start, sample(start))
        if isinstance(value, Exception):
            raise value
        return value


class FallbackTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.season = Path(temp.name) / 'data' / '2026-27'
        self.cache = Path(temp.name) / 'cache'
        self.source = Replay()
        use_source = patch.object(nightly.cs, 'Client', return_value=self.source)
        use_source.start()
        self.addCleanup(use_source.stop)

    def fetch(self, periods, bounds=(), confirmed=True):
        return nightly.fetch_periods(GID, bounds, periods, self.season, self.cache,
                                     final_confirmed=confirmed)

    def test_requests_only_missing_period_and_validates_pair(self):
        self.source.data[61_000] = sample(61_000, ball=False)
        self.source.data[101_000] = http_error(404)
        self.assertEqual(self.fetch([2]), {})
        self.assertEqual(self.source.windows, [(61_000, 100_999), (101_000, 111_000)])
        self.source.data[101_000] = sample(105_000)
        result = self.fetch([2])
        with zipfile.ZipFile(self.season / result[2]) as z:
            self.assertEqual(json.loads(z.read('coverage.json'))['player_and_ball_timestamps'], 1)
        start_count = len(self.source.windows)
        self.assertEqual(self.fetch([2]), result)
        self.assertEqual(len(self.source.windows), start_count)

    def test_quota_checkpoint_and_completed_period_survive(self):
        self.source.data[101_000] = nightly.cs.Cooldown('retry tomorrow')
        with self.assertRaises(nightly.SourceDeferred) as stop:
            self.fetch([1, 2])
        self.assertEqual(set(stop.exception.completed), {1})
        self.assertFalse((self.season / f'courtsketch-periods/{GID}/Q2.zip').exists())
        self.source.windows.clear()
        del self.source.data[101_000]
        self.assertEqual(set(self.fetch([1, 2])), {1, 2})
        self.assertEqual(self.source.windows, [(101_000, 111_000)])

    def test_no_break_frames_and_respects_official_boundaries(self):
        bounds = [{'period': 2, 'start_ms': 65_000, 'end_ms': 106_010}]
        self.assertEqual(set(self.fetch([2], bounds=bounds)), {2})
        self.assertEqual(self.source.windows, [(65_000, 104_999), (105_000, 106_010)])
        self.assertEqual(list(nightly.windows(0, 40_000)), [(0, 39_998), (39_999, 40_000)])

    def test_no_archive_for_unfinished_game_or_ambiguous_bounds(self):
        self.source.game_status = 2
        self.assertEqual(self.fetch([1], confirmed=False), {})
        self.assertEqual(self.source.windows, [])
        self.source.periods = [(1_000, 52_000), (51_300, 111_000)]
        self.assertEqual(self.fetch([1, 2]), {})
        self.assertEqual(self.source.windows, [])

    def test_legacy_zip_counts_only_pairs_inside_a_period(self):
        legacy = self.season / 'games' / f'{GID}.zip'
        legacy.parent.mkdir(parents=True)
        with zipfile.ZipFile(legacy, 'w') as z:
            z.writestr('index.json', self.source.fetch('/tracking/game/'+GID))
            z.writestr('frames/0-39999.json', sample(2500))
            z.writestr('frames/52000-59999.json', sample(55_000))  # break
            z.writestr('frames/61000-100999.json', sample(66_000, player=False))
        result = self.fetch([1, 2])
        self.assertEqual(result[1], 'games/'+GID+'.zip')
        self.assertTrue(result[2].endswith('Q2.zip'))
        self.assertTrue(all(start >= 61_000 for start, _ in self.source.windows))


class RateLimitTest(unittest.TestCase):
    def test_saved_retry_after_defers_instead_of_blocking_the_hosted_runner(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            with patch.object(nightly.cs, 'urlopen',
                              side_effect=http_error(429, b'hourly limit', {'Retry-After': '7200'})) as get:
                with self.assertRaises(nightly.cs.Cooldown):
                    nightly.cs.Client(cache, max_wait=10).fetch('/tracking/game/'+GID)
                with self.assertRaises(nightly.cs.Cooldown):
                    nightly.cs.Client(cache, max_wait=10).fetch('/tracking/game/'+GID)
                self.assertEqual(get.call_count, 1)
                self.assertGreater(float((cache / 'retry-after.txt').read_text()),
                                   nightly.cs.time.time() + 7100)


if __name__ == '__main__':
    unittest.main()

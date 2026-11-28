"""Fill missing game periods from CourtSketch while respecting the public replay quota."""
from collections import defaultdict
from contextlib import closing
import gzip
import json
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError
import zipfile

import download_courtsketch as cs


class SourceDeferred(Exception):
    """Stop using CourtSketch for this run. Earlier finished periods are still usable."""

    def __init__(self, message, completed):
        super().__init__(message)
        self.completed = dict(completed)


def period_bounds(index, supplied):
    # An index's play.t is the event timestamp. play.s may describe a clip
    # starting before the event. Only use in-period basketball actions for bounds.
    live = defaultdict(list)
    actions = {'2pt', '3pt', 'freethrow', 'rebound', 'turnover', 'jumpball', 'steal', 'block'}
    for play in index.get('plays', []):
        period, stamp = play.get('p'), play.get('t')
        if type(period) is int and type(stamp) is int and play.get('type') in actions:
            live[period].append(stamp)
    ranges = {p: (min(stamps), max(stamps)) for p, stamps in live.items()
              if max(stamps) > min(stamps)}
    for item in supplied or ():
        p, lo, hi = item['period'], item['start_ms'], item['end_ms']
        if all(type(v) is int for v in (p, lo, hi)) and p > 0 and hi > lo:
            ranges[p] = (lo, hi)
    # Mixed-source timestamps should still describe distinct periods. If two
    # boundaries disagree enough to overlap, leave those periods pending.
    ordered = sorted(ranges)
    bad = set()
    for previous, following in zip(ordered, ordered[1:]):
        if ranges[previous][1] >= ranges[following][0]:
            bad.update((previous, following))
    return {p: bounds for p, bounds in ranges.items() if p not in bad}


def count_pairs(data, lo, hi):
    series = list(data['players'].values())
    return sum(lo <= stamp <= hi and cs.has_xy(data['ball'][i]) and
               any(cs.has_xy(player[i]) for player in series)
               for i, stamp in enumerate(data['t']))


def read_index(raw, gid):
    index = json.loads(raw)['index']
    if str(index['game_id']) != gid:
        raise ValueError(f'CourtSketch returned another game for {gid}')
    return index


def legacy_periods(archive, gid, supplied, missing):
    """Identify usable periods in an original whole-game ZIP without copying it."""
    found = set()
    with zipfile.ZipFile(archive) as z:
        ranges = period_bounds(read_index(z.read('index.json'), gid), supplied)
        pending = set(missing) & ranges.keys()
        for filename in z.namelist():
            if not pending:
                break
            match = re.fullmatch(r'frames/(\d+)-(\d+)\.json', filename)
            if not match:
                continue
            start, end = map(int, match.groups())
            touching = [p for p in pending if start <= ranges[p][1] and end >= ranges[p][0]]
            if not touching:
                continue
            data = cs.parse_window(z.read(filename), start, end)
            for p in touching:
                if count_pairs(data, *ranges[p]):
                    pending.remove(p)
                    found.add(p)
    return found


def windows(lo, hi):
    # CourtSketch requires t1 > t0. Avoid a one-timestamp tail without letting
    # an interval extend across the end of a period or overlap its predecessor.
    while hi > lo:
        end = min(hi, lo + cs.CHUNK_MS - 1)
        if hi - end == 1:
            end -= 1
        yield lo, end
        lo = end + 1


def fetch_period(client, gid, period, interval, index_raw, target, state):
    """Publish after all windows have been queried, with positive paired data."""
    lo, hi = interval
    checkpoint = state / f'{gid}-Q{period}.sqlite3'
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = target.with_suffix('.zip.part')
    try:
        with closing(sqlite3.connect(checkpoint)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS windows (lo INTEGER, hi INTEGER, '
                       'body BLOB, PRIMARY KEY(lo,hi))')
            paired = requested = absent = 0
            with zipfile.ZipFile(stage, 'w', zipfile.ZIP_DEFLATED, compresslevel=4) as z:
                z.writestr('index.json', index_raw)
                for start, end in windows(lo, hi):
                    requested += 1
                    row = db.execute('SELECT body FROM windows WHERE lo=? AND hi=?',
                                     (start, end)).fetchone()
                    if row is None:
                        try:
                            raw = client.fetch(f'/tracking/frames/{gid}?t0={start}&t1={end}')
                        except HTTPError as err:
                            if err.code != 404:
                                raise
                            raw = None
                        # Do not persist a malformed response after a transient source error.
                        data = cs.parse_window(raw, start, end) if raw is not None else None
                        blob = gzip.compress(raw, 2, mtime=0) if raw is not None else None
                        with db:
                            db.execute('INSERT OR REPLACE INTO windows VALUES(?,?,?)',
                                       (start, end, blob))
                    else:
                        raw = gzip.decompress(row[0]) if row[0] is not None else None
                        data = cs.parse_window(raw, start, end) if raw is not None else None
                    if raw is None:
                        absent += 1
                        continue
                    paired += count_pairs(data, start, end)
                    z.writestr(f'frames/{start}-{end}.json', raw)
                if paired:
                    coverage = dict(game_id=gid, source='CourtSketch', period=period,
                                    first_requested=lo, last_requested=hi, windows=requested,
                                    windows_404=absent, player_and_ball_timestamps=paired)
                    z.writestr('coverage.json', json.dumps(coverage, indent=2)+'\n')
        if paired:
            stage.replace(target)
        # Wholly empty periods must be re-queried on a later night.
        checkpoint.unlink(missing_ok=True)
        return bool(paired)
    finally:
        stage.unlink(missing_ok=True)


def fetch_periods(gid, bounds, periods, season_dir, cache_dir, *, final_confirmed=False):
    """Return verified period -> source path (relative to season_dir); omitted periods are pending.

    cache_dir persists between nightly runs. On quota, SourceDeferred.completed
    contains already archived periods and the cache holds unfinished windows.
    """
    gid = str(gid)
    if not re.fullmatch(r'[0-9]{10}', gid):
        raise ValueError('Expected a 10-digit NBA game ID')
    wanted = set(periods)
    if any(type(p) is not int or p < 1 for p in wanted):
        raise ValueError('Invalid period number')
    season_dir = Path(season_dir)
    state = Path(cache_dir) / 'courtsketch'
    result = {}
    with cs.single_writer(state):
        targets = {p: season_dir / 'courtsketch-periods' / gid / f'Q{p}.zip' for p in wanted}
        for p, target in targets.items():
            if target.is_file():
                with zipfile.ZipFile(target) as z:
                    info = json.loads(z.read('coverage.json'))
                    if (info.get('game_id') != gid or info.get('period') != p or
                            info.get('player_and_ball_timestamps', 0) <= 0):
                        raise ValueError(f'Invalid coverage receipt in {target}')
                result[p] = target.relative_to(season_dir).as_posix()
        legacy = season_dir / 'games' / f'{gid}.zip'
        if wanted - result.keys() and legacy.is_file():
            for p in legacy_periods(legacy, gid, bounds, wanted - result.keys()):
                result[p] = legacy.relative_to(season_dir).as_posix()
        if wanted == result.keys():
            return result
        client = cs.Client(state, max_wait=10)
        try:
            if not final_confirmed:
                cs.confirm_final(client, gid)
            index_raw = client.fetch(f'/tracking/game/{gid}')
            index = read_index(index_raw, gid)
            limits = index.get('frames') or {}
            first, last = limits.get('first_ts'), limits.get('last_ts')
            if type(first) is not int or type(last) is not int or last <= first:
                return result
            ranges = period_bounds(index, bounds)
            for p in sorted((wanted - result.keys()) & ranges.keys()):
                lo, hi = max(first, ranges[p][0]), min(last, ranges[p][1])
                if hi > lo and fetch_period(client, gid, p, (lo, hi), index_raw, targets[p], state):
                    result[p] = targets[p].relative_to(season_dir).as_posix()
        except cs.Cooldown as err:
            raise SourceDeferred(str(err), result) from err
        except cs.Unavailable:
            pass
        except HTTPError as err:
            if err.code in (401, 403):
                raise SourceDeferred(f'CourtSketch returned HTTP {err.code}.', result) from err
            if err.code != 404:
                raise
    return result

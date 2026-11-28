"""Official game discovery and incremental Hoopology updates for the nightly job."""
import datetime as dt
from email.utils import parsedate_to_datetime
import gzip
import json
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.error import HTTPError

import download_hoopology as hoop


class SourceDeferred(Exception):
    """Do not request Hoopology again in this run. Other providers remain available."""

    def __init__(self, message, retry_at=None):
        super().__init__(message)
        self.retry_at = retry_at
        self.periods = set()


class NightlyClient(hoop.Client):
    def on_http_error(self, url, error):
        if not url.startswith(hoop.HOOP + "/"):
            return
        if error.code not in (401, 403, 429, 503):
            return
        retry = (error.headers or {}).get("Retry-After", "")
        if error.code == 503 and not retry:
            return
        when = None
        if retry:
            try:
                when = time.time() + max(0, int(retry))
            except ValueError:
                try:
                    when = parsedate_to_datetime(retry).timestamp()
                except (TypeError, ValueError, OverflowError):
                    pass
        raise SourceDeferred(f"Hoopology HTTP {error.code}; retry in a later run", when) from error


_client = NightlyClient()


def discover(start, end, *, client=None):
    """Map NBA game IDs to the schedule date on which the NBA listed the game."""
    games = {}
    while start <= end:
        for gid in hoop.selected_games(client or _client, start, start):
            games[gid] = start.isoformat()
        start += dt.timedelta(days=1)
    return games


def inspect_game(gid, *, client=None):
    """Get official game status and period count even when either tracking site is down."""
    page = (client or _client).nba(f"/game/{gid}/play-by-play")
    info = hoop.nba_game_info(gid, page)
    if not info["final"]:
        return info
    # Save just the inputs needed for exact bounds when replay wall times arrive.
    # The private field stays out of receipts.
    game = page["game"]
    period_actions = [a for a in (page.get("playByPlay") or {}).get("actions", [])
                      if str(a.get("actionType")).lower() == "period"]
    info["_timing_page"] = {"game":{"period":info["periods"],"gameTimeUTC":game.get("gameTimeUTC")},
                            "playByPlay":{"actions":period_actions}}
    try:
        info.update(hoop.period_timing(info["_timing_page"], []))
    except (AttributeError, KeyError, TypeError, ValueError):
        # A confirmed final game can still be recovered from either replay feed's own clock.
        pass
    return info


def supplemental_file(gid, period, season_dir):
    return Path(season_dir) / "hoopology-periods" / gid / f"Q{period}.windows.jsonl.gz"


def stored_periods(gid, season_dir, known_periods=()):
    """Recover completed writes after an interruption before the queue was saved."""
    observed = set(known_periods)
    source_dir = Path(season_dir) / "hoopology"
    archive = source_dir / f"{gid}.windows.jsonl.gz"
    receipt = source_dir / "updates" / f"{gid}.json"
    if archive.exists() and receipt.exists():
        summary = json.loads(receipt.read_text(encoding="utf-8"))
        if summary["game_id"] == gid and summary["file"] == archive.name:
            observed.update(int(p) for p,n in summary["player_ball_frames_by_period"].items() if n > 0)
    for path in (Path(season_dir) / "hoopology-periods" / gid).glob("Q*.windows.jsonl.gz"):
        token = path.name.split(".", 1)[0][1:]
        if token.isdecimal():
            observed.add(int(token))
    return observed


def fetch_period(client, gid, period, interval, output, cache_dir):
    """Recover one missing period without rewriting any previously saved source file."""
    first, last = interval["start_ms"], interval["end_ms"]
    checkpoint = cache_dir / f"{gid}.Q{period}.sqlite"
    stage = checkpoint.with_suffix(".part")
    db = sqlite3.connect(checkpoint)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS windows(lo INTEGER,hi INTEGER,raw BLOB,paired INTEGER,PRIMARY KEY(lo,hi))")
        count = 0
        with stage.open("wb") as file, gzip.GzipFile(fileobj=file,mode="wb",filename="",mtime=0,compresslevel=3) as stream:
            for lo in range(first, last+1, hoop.STEP):
                hi = min(lo+hoop.STEP-1, last)
                row = db.execute("SELECT raw,paired FROM windows WHERE lo=? AND hi=?", (lo,hi)).fetchone()
                if row is None:
                    code, body = client.hoop("play-replay", {"gameId":gid,"from":lo,"to":hi}, allow_404=True)
                    counts = hoop.validate_window(code, body, lo)
                    if any(f["t"] > hi for f in body.get("frames", [])):
                        raise ValueError(f"Hoopology returned frames beyond the requested period for {gid} Q{period}")
                    raw = json.dumps({"from":lo,"to":hi,"http_status":code,"response":body},
                                     ensure_ascii=False,separators=(",",":")).encode()
                    with db:
                        db.execute("INSERT INTO windows VALUES (?,?,?,?)",(lo,hi,gzip.compress(raw,1,mtime=0),counts[2]))
                    paired = counts[2]
                else:
                    raw, paired = gzip.decompress(row[0]), row[1]
                count += paired
                stream.write(raw + b"\n")
        if count:
            output.parent.mkdir(parents=True, exist_ok=True)
            # Destination and its .part share a filesystem even if cache is mounted elsewhere.
            pending = output.with_suffix(".part")
            shutil.copyfile(stage, pending)
            pending.replace(output)
    finally:
        db.close()
        stage.unlink(missing_ok=True)
    checkpoint.unlink()
    return bool(count)


def fetch_hoop(gid, info, season_dir, cache_dir, known_periods, *, wanted=None, client=None):
    """Return covered Hoopology periods; known marks stored archive data in a sparse checkout."""
    if not info.get("final"):
        return set(known_periods)
    client = client or _client
    season_dir, cache_dir = Path(season_dir), Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    hold = cache_dir / "retry-after.txt"
    observed = stored_periods(gid, season_dir, known_periods)
    all_periods = set(range(1,info["periods"]+1))
    missing = (all_periods if wanted is None else all_periods.intersection(wanted)) - observed
    if not missing:
        return observed
    try:
        if hold.exists() and float(hold.read_text(encoding="ascii")) > time.time():
            raise SourceDeferred("Hoopology Retry-After window is still active", float(hold.read_text(encoding="ascii")))
        info["available"] = hoop.available(client, gid)
        if not info["available"]:
            return observed
        page = info.get("_timing_page")
        if page:
            try:
                plays = hoop.hoop_plays(client, gid)
            except (HTTPError, KeyError, ValueError):
                if not info.get("game_period_bounds_ms"):
                    raise
                plays = []
            if plays and not page["game"].get("gameTimeUTC"):
                first = min(p["at"] for p in plays)
                page = {**page, "game": {**page["game"], "gameTimeUTC": dt.datetime.fromtimestamp(first/1000,dt.timezone.utc).isoformat()}}
            if page["game"].get("gameTimeUTC"):
                info.update(hoop.period_timing(page, plays))
        archive = season_dir / "hoopology" / f"{gid}.windows.jsonl.gz"
        if missing == all_periods and not archive.is_file() and info.get("final_buzzer_ms"):
            archive.parent.mkdir(parents=True, exist_ok=True)
            public_info = {k:v for k,v in info.items() if not k.startswith("_")}
            hoop.fetch_archive(client,public_info,archive,cache_dir/(gid+".sqlite"),accept_partial=True)
            return stored_periods(gid, season_dir, observed)
        for interval in info.get("game_period_bounds_ms", []):
            p = interval["period"]
            if p in missing and fetch_period(client,gid,p,interval,supplemental_file(gid,p,season_dir),cache_dir):
                observed.add(p)
    except SourceDeferred as exc:
        exc.periods = observed
        if exc.retry_at and exc.retry_at > time.time():
            temp = hold.with_suffix(".tmp")
            temp.write_text(str(exc.retry_at), encoding="ascii")
            temp.replace(hold)
        raise
    return observed

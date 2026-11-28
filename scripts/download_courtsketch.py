"""Save the public CourtSketch game index, tracking stats and coordinate windows."""
import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
import gzip
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zipfile


BASE = "https://www.courtsketch.com/api"
DEFAULT_DATA = Path(__file__).resolve().parents[1] / "data"
CHUNK_MS = 40_000
NBA_STATE = re.compile(rb'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


class Unavailable(Exception):
    """The game has no published frame index or no usable coordinates."""


class Cooldown(Exception):
    """A caller with a short wait budget should resume after the saved cooldown."""


def season_for(gid):
    year = int(gid[3:5])
    first = 1900 + year if year >= 46 else 2000 + year
    return f"{first}-{(first + 1) % 100:02d}"


def retry_seconds(value, now):
    if not value:
        return 0
    if value.strip().isdigit():
        return int(value.strip())
    try:
        return max(0, (parsedate_to_datetime(value).timestamp() - now))
    except (TypeError, ValueError, OverflowError):
        return 0


@contextmanager
def single_writer(directory):
    """Prevent competing downloads and share the source's cooldown across runs."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "collector.lock").open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another CourtSketch downloader is using this data directory.") from exc
        yield


class Client:
    def __init__(self, cache, *, max_wait=None):
        self.hold_file = cache / "retry-after.txt"
        self.next_start = 0.0
        self.hold_until = float(self.hold_file.read_text()) if self.hold_file.exists() else 0.0
        self.max_wait = max_wait

    def fetch(self, route):
        nba_page = route.startswith("https://www.nba.com/")
        url = route if nba_page else BASE + route
        accept = "text/html" if nba_page else "application/json"
        for attempt in range(6):
            wait = max(0, self.next_start - time.monotonic(), self.hold_until - time.time())
            if self.max_wait is not None and wait > self.max_wait:
                raise Cooldown(f"Source cooldown until {self.hold_until:.0f} UTC (Unix seconds).")
            time.sleep(wait)
            self.next_start = time.monotonic() + 1
            req = Request(url, headers={"Accept": accept, "Accept-Encoding": "gzip",
                                                  "User-Agent": "NBA-tracking-archive/1.0"})
            try:
                with urlopen(req, timeout=30) as response:
                    raw = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return raw
            except HTTPError as exc:
                if exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
                now = time.time()
                delay = max(2 ** (attempt + 1), retry_seconds(exc.headers.get("Retry-After"), now))
                if exc.code == 429:
                    body = exc.read()
                    if exc.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                    delay = max(delay, 3600 if b"hour" in body.lower() else 60)
                self.hold_until = now + delay + 1
                temp = self.hold_file.with_suffix(".tmp")
                temp.write_text(str(self.hold_until), encoding="ascii")
                temp.replace(self.hold_file)
                when = datetime.fromtimestamp(self.hold_until,timezone.utc).isoformat(timespec="seconds")
                print(f"HTTP {exc.code}. Next eligible request at {when}.",file=sys.stderr,flush=True)
                if self.max_wait is not None and (exc.code == 429 or delay > self.max_wait):
                    raise Cooldown(f"HTTP {exc.code}; retry after {when}.") from exc
                if attempt == 5:
                    raise
            except (URLError, OSError, EOFError):
                if attempt == 5:
                    raise
                time.sleep(2 ** (attempt + 1))


def bounds(first, last):
    for lo in range(first, last + 1, CHUNK_MS):
        yield lo, max(lo + 1, min(last, lo + CHUNK_MS - 1))


def has_xy(point):
    return (isinstance(point, list) and len(point) >= 2
            and all(type(axis) in (int, float) and math.isfinite(axis) for axis in point[:2]))


def confirm_final(client, gid):
    url = f"https://www.nba.com/game/{gid}/play-by-play"
    try:
        html = client.fetch(url)
    except HTTPError as exc:
        if exc.code == 404:
            raise Unavailable("NBA game page unavailable. Retry once final status is published.") from exc
        raise
    match = NBA_STATE.search(html)
    if match is None:
        raise Unavailable("The NBA page does not expose its game status. Retry after publication.")
    game = json.loads(match[1])["props"]["pageProps"]["game"]
    if str(game.get("gameId")) != gid:
        raise ValueError(f"NBA game ID mismatch for {gid}")
    if str(game.get("gameStatus")) != "3":
        raise Unavailable("The NBA has not marked this game final. Retry after the game.")


def parse_window(raw, lo, hi):
    data = json.loads(raw)
    ts, ball, players = data["t"], data["ball"], data["players"]
    if len(ts) != len(ball) or any(len(rows) != len(ts) for rows in players.values()):
        raise ValueError(f"Position arrays have different lengths in {lo}-{hi}")
    if any(not key.isdecimal() for key in players):
        raise ValueError(f"Unexpected player ID in {lo}-{hi}")
    for series in (ball, *players.values()):
        if any(point is not None and not has_xy(point) for point in series):
            raise ValueError(f"Invalid coordinate pair in {lo}-{hi}")
    if ts and (ts[0] < lo or ts[-1] > hi or ts != sorted(set(ts))):
        raise ValueError(f"Unexpected timestamps in {lo}-{hi}")
    return data


def archive_game(client, listing, target, state):
    gid = listing["id"]
    confirm_final(client, gid)
    try:
        index_raw = client.fetch(f"/tracking/game/{gid}")
    except HTTPError as exc:
        if exc.code == 404:
            raise Unavailable("CourtSketch reports no tracking for this game.") from exc
        raise
    idx = json.loads(index_raw)["index"]
    if str(idx["game_id"]) != gid:
        raise ValueError("Game ID differs from requested ID.")
    frames = idx.get("frames") or {}
    first, last = frames.get("first_ts"), frames.get("last_ts")
    if not isinstance(first, int) or not isinstance(last, int) or last < first:
        raise Unavailable("The game index has no coordinate time range.")
    try:
        stats_raw = client.fetch(f"/live_game/tracking_stats/{gid}")
        json.loads(stats_raw)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        stats_raw = b'{"available":false,"http_status":404}'

    checkpoint = state / f"{gid}.sqlite3"
    database = sqlite3.connect(checkpoint)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(".zip.part")
    try:
        database.execute("CREATE TABLE IF NOT EXISTS windows (lo INTEGER, hi INTEGER, body BLOB, PRIMARY KEY(lo,hi))")
        database.execute("CREATE TABLE IF NOT EXISTS version (stamp TEXT)")
        stamp = json.dumps([first,last,frames.get("rows")])
        if database.execute("SELECT stamp FROM version").fetchone() != (stamp,):
            with database:
                database.execute("DELETE FROM windows")
                database.execute("DELETE FROM version")
                database.execute("INSERT INTO version VALUES (?)",(stamp,))
        counts = dict(timestamps=0, ball_observations=0, player_observations=0,
                      player_and_ball_timestamps=0, all_ten_and_ball_timestamps=0, empty_windows=0, windows=0)
        first_seen = last_seen = None
        with zipfile.ZipFile(part,"w",zipfile.ZIP_DEFLATED,compresslevel=5) as out:
            out.writestr("index.json", index_raw)
            out.writestr("stats.json", stats_raw)
            for lo,hi in bounds(first,last):
                row = database.execute("SELECT body FROM windows WHERE lo=? AND hi=?", (lo,hi)).fetchone()
                if row is None:
                    raw = client.fetch(f"/tracking/frames/{gid}?t0={lo}&t1={hi}")
                    data = parse_window(raw,lo,hi)
                    with database:
                        database.execute("INSERT INTO windows VALUES (?,?,?)",(lo,hi,gzip.compress(raw,3,mtime=0)))
                else:
                    raw = gzip.decompress(row[0])
                    data = parse_window(raw,lo,hi)
                ts, ball, players = data["t"], data["ball"], data["players"]
                if ts:
                    if last_seen is not None and ts[0] <= last_seen:
                        raise ValueError("Frame timestamps overlap across windows.")
                    first_seen = ts[0] if first_seen is None else first_seen
                    last_seen = ts[-1]
                counts["windows"] += 1
                counts["empty_windows"] += int(not ts)
                counts["timestamps"] += len(ts)
                counts["ball_observations"] += sum(v is not None for v in ball)
                counts["player_observations"] += sum(v is not None for seq in players.values() for v in seq)
                if players:
                    for b, points in zip(ball, zip(*players.values())):
                        if b is not None:
                            present = sum(point is not None for point in points)
                            counts["player_and_ball_timestamps"] += int(present > 0)
                            counts["all_ten_and_ball_timestamps"] += int(present == 10)
                out.writestr(f"frames/{lo}-{hi}.json",raw)
            if counts["player_and_ball_timestamps"] == 0:
                with database:
                    database.execute("DELETE FROM windows")
                raise Unavailable("No timestamp has both a player and the ball. Retry after publication.")
            coverage = dict(game_id=gid, date=idx["date"], away=idx["away"]["tricode"],
                            home=idx["home"]["tricode"], source_complete=listing.get("complete"),
                            source_index_rows=frames.get("rows"), first_requested=first,
                            last_requested=last, first_timestamp=first_seen,last_timestamp=last_seen,**counts)
            out.writestr("coverage.json",json.dumps(coverage,indent=2))
        with zipfile.ZipFile(part) as z:
            bad = z.testzip()
        if bad is not None:
            raise ValueError(f"ZIP integrity check failed in {bad}")
        part.replace(target)
    finally:
        database.close()
        part.unlink(missing_ok=True)
    checkpoint.unlink()
    print(f"Saved {target} ({counts['timestamps']:,} timestamps)",flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", "--game-id", action="append", default=[], metavar="GAME_ID",
                        help="ten-digit NBA game ID; repeat to select additional games")
    parser.add_argument("--date",type=date.fromisoformat,help="one catalog date (YYYY-MM-DD)")
    parser.add_argument("--start", "--from-date",type=date.fromisoformat, help="first game date, inclusive (YYYY-MM-DD)")
    parser.add_argument("--end", "--to-date",type=date.fromisoformat, help="last game date, inclusive (YYYY-MM-DD)")
    parser.add_argument("--season",help="filter by season, e.g. 2026-27 (otherwise inferred from NBA ID)")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA, help="archive data root (default: bundle's data folder)")
    parser.add_argument("--list",action="store_true",help="show selections and existing files without downloading game data")
    args = parser.parse_args()
    if args.date:
        if args.game or args.start or args.end:
            parser.error("use --date by itself to select one day")
        args.start = args.end = args.date
    if args.season and not re.fullmatch(r"\d{4}-\d{2}",args.season):
        parser.error("--season expects YYYY-YY")
    if args.game and (args.start or args.end):
        parser.error("choose --game or a date range")
    if not args.game and not (args.start and args.end):
        parser.error("supply --game or both --start and --end")
    if args.start and args.end < args.start:
        parser.error("--end precedes --start")
    if any(not re.fullmatch(r"[0-9]{10}",gid) for gid in args.game):
        parser.error("each --game expects a ten-digit NBA game ID, including leading zeros")
    if args.season and any(season_for(gid)!=args.season for gid in args.game):
        parser.error("game ID does not match --season")
    data = args.data_dir.expanduser().resolve()
    state = data / ".download-cache" / "courtsketch"
    requested = list(dict.fromkeys(args.game))

    def target(gid):
        return data / season_for(gid) / "games" / f"{gid}.zip"

    if requested and all(target(gid).is_file() for gid in requested):
        for gid in requested:
            print(f"Already saved {target(gid)}")
        return 0
    with single_writer(state):
        client = Client(state)
        catalog = json.loads(client.fetch("/tracking/games"))
        mapped = {g["id"]:g for g in catalog}
        if requested:
            selected = [mapped.get(gid,{"id":gid}) for gid in requested]
        else:
            selected = sorted((g for g in catalog if re.fullmatch(r"[0-9]{10}",g["id"])
                               and args.start.isoformat() <= g["date"] <= args.end.isoformat()
                               and (not args.season or season_for(g["id"]) == args.season)),
                              key=lambda g: (g["date"],g["id"]))
        if not selected:
            print("The current public catalog has no games for this selection.")
        failures = 0
        for g in selected:
            gid = g["id"]
            path = target(gid)
            if path.is_file():
                print(f"Already saved {path}")
            elif args.list:
                print(f"{gid}  {g.get('date','unlisted')}  {g.get('away','?')} @ {g.get('home','?')}")
            else:
                try:
                    archive_game(client,g,path,state)
                except Unavailable as exc:
                    print(f"{gid}: {exc}",file=sys.stderr)
                    failures += 1
        return int(bool(failures))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile) as exc:
        sys.exit(f"CourtSketch download stopped: {exc}")

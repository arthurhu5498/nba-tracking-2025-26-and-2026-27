"""Download finished NBA games from Hoopology's public replay viewer.

Python 3.11+, standard library only. Run with --help for examples.
"""
import argparse
import datetime as dt
from email.utils import parsedate_to_datetime
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


NBA = "https://www.nba.com"
HOOP = "https://hoopologyviz.com/api"
STEP = 30_000
PAD = 120_000
STATE = re.compile(rb'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
WALL_TIME = re.compile(r'\((\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AP]M)\s+([A-Z]+)\)', re.I)
ZONES = {"EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6,
         "PST": -8, "PDT": -7, "UTC": 0, "GMT": 0}


class Client:
    def __init__(self):
        self.next_request = 0

    def on_http_error(self, url, error):
        """Called before retrying. A scheduled collector may defer source-wide limits."""

    def get(self, url, *, html=False, allow_404=False):
        """Space requests, retry transient errors, and honor Retry-After."""
        for attempt in range(5):
            time.sleep(max(0, self.next_request-time.monotonic()))
            self.next_request = time.monotonic() + 0.35
            req = urllib.request.Request(url, headers={
                "Accept": "text/html" if html else "application/json",
                "Accept-Encoding": "gzip", "User-Agent": "NBA-tracking-personal-archive/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    body = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                    return 200, body if html else json.loads(body)
            except urllib.error.HTTPError as err:
                self.on_http_error(url, err)
                if allow_404 and err.code == 404:
                    raw = err.read()
                    if err.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return 404, json.loads(raw)
                if err.code not in (408, 429, 500, 502, 503, 504) or attempt == 4:
                    raise
                wait = 20 if err.code == 429 else 1
                retry = err.headers.get("Retry-After", "")
                if retry:
                    try:
                        wait = max(wait, float(retry))
                    except ValueError:
                        wait = max(wait, parsedate_to_datetime(retry).timestamp()-time.time())
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == 4:
                    raise
                wait = 1
            self.next_request = time.monotonic() + max(wait, 2**attempt)

    def nba(self, page):
        _, html = self.get(NBA + page, html=True)
        found = STATE.search(html)
        if found is None:
            raise ValueError("NBA page format changed; missing public page data: " + page)
        return json.loads(found[1])["props"]["pageProps"]

    def hoop(self, route, query, *, allow_404=False):
        return self.get(HOOP + "/" + route + "?" + urllib.parse.urlencode(query),
                        allow_404=allow_404)


def game_id(value):
    if re.fullmatch(r"00[0-9]{8}", value) is None:
        raise argparse.ArgumentTypeError("expected a 10-digit NBA game ID with leading zeros")
    return value


def selected_games(client, start, end):
    ids = []
    while start <= end:
        day = start.isoformat()
        page = client.nba("/games?date=" + day)
        if page.get("selectedDate") != day or page.get("hasError"):
            raise ValueError("Schedule unavailable for " + day)
        modules = page["gameCardFeed"]["modules"]
        games = [c["cardData"] for m in modules for c in m.get("cards", [])
                 if c.get("cardData", {}).get("gameId")]
        count = page.get("allGamesInCurrentYear", {}).get(str(start.year), {}).get(day)
        if not games and count != 0:
            raise ValueError("NBA has not confirmed an empty daily schedule: " + day)
        if type(count) is int and len({g["gameId"] for g in games}) < count:
            raise ValueError("NBA returned fewer game cards than its daily schedule count: " + day)
        ids.extend(str(g["gameId"]) for g in games if str(g["gameId"]).startswith("00"))
        start += dt.timedelta(days=1)
    return list(dict.fromkeys(ids))


def source_time(action, tip):
    stamp = action.get("timeActual")
    if stamp:
        actual = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if actual.tzinfo:
            return round(actual.timestamp()*1000)
    match = WALL_TIME.search(action.get("description") or "")
    if not match or match[5].upper() not in ZONES:
        return None
    hour, minute, sec, ampm, abbr = match.groups()
    zone = dt.timezone(dt.timedelta(hours=ZONES[abbr.upper()]))
    hour = int(hour) % 12 + (12 if ampm.upper() == "PM" else 0)
    wall = tip.astimezone(zone).replace(hour=hour, minute=int(minute), second=int(sec or 0), microsecond=0)
    best = min((wall+dt.timedelta(days=d) for d in (-1,0,1)), key=lambda t: abs(t-tip))
    return round(best.timestamp()*1000)


def final_period_count(game):
    """A complete final line score resolves stale OT flags in the NBA game header."""
    reported = int(game.get("period") or 0)
    teams = [game["homeTeam"], game["awayTeam"]]
    if any(not t.get("periods") or t.get("score") is None for t in teams):
        return reported
    lines = [t["periods"] for t in teams]
    n = len(lines[0])
    if n < 4 or any([row.get("period") for row in line] != list(range(1,n+1)) for line in lines):
        return reported
    if any(type(row.get("score")) is not int or row["score"] < 0 for line in lines for row in line):
        return reported
    final = [t["score"] for t in teams]
    if final[0] == final[1] or final != [sum(row["score"] for row in line) for line in lines]:
        return reported
    totals = [0,0]
    for p, (home,away) in enumerate(zip(*lines),1):
        totals[0] += home["score"]
        totals[1] += away["score"]
        if p >= 4 and totals[0] != totals[1]:
            return p if totals == final else reported
    return reported


def nba_game_info(gid, page):
    game = page["game"]
    if game["gameId"] != gid:
        raise ValueError("NBA returned a different game")
    doy = dt.date.fromisoformat(game["gameCode"].split("/")[0])
    yr = int(gid[3:5])
    year = next(y for y in range(doy.year-2, doy.year+1) if y % 100 == yr)
    info = {"game_id": gid, "date": doy.isoformat(), "season": f"{year}-{(year+1)%100:02}",
            "away": game["awayTeam"]["teamTricode"], "home": game["homeTeam"]["teamTricode"],
            "final": int(game["gameStatus"]) == 3, "periods": int(game.get("period") or 0),
            "game_period_bounds_ms": []}
    if info["final"]:
        info["periods"] = final_period_count(game)
        if info["periods"] < 4:
            raise ValueError("Final game has no complete period count")
    return info

def period_timing(page, plays):
    game = page["game"]
    periods = final_period_count(game) if "homeTeam" in game and "awayTeam" in game else int(game["period"])
    tip = dt.datetime.fromisoformat(game["gameTimeUTC"].replace("Z","+00:00"))
    if tip.tzinfo is None:
        raise ValueError("NBA scheduled tip has no time zone")
    boundaries = {}
    official_interior = {}
    for action in (page.get("playByPlay") or {}).get("actions", []):
        if str(action.get("actionType")).lower() == "period":
            stamp = source_time(action, tip)
            if stamp:
                key = (int(action["period"]), str(action.get("subType")).lower())
                boundaries.setdefault(key, []).append(stamp)
                wall = WALL_TIME.search(action.get("description") or "")
                coarse = not action.get("timeActual") and wall and not wall[3]
                # A start reported only to the minute may occur up to 59.999s later.
                inside = stamp + (59_999 if coarse and key[1] == "start" else 0)
                official_interior.setdefault(key, []).append(inside)
    replay_periods = {}
    live_events = {}
    for play in plays:
        p = int(play["period"])
        if play.get("kind") in ("period","game"):
            key = (p, play.get("sub"))
            boundaries.setdefault(key, []).append(play["at"])
            if play["kind"] == "period":
                replay_periods.setdefault(key, []).append(play["at"])
        if play.get("kind") in ("2pt","3pt","freethrow","rebound","turnover","jumpball"):
            live_events.setdefault(p, []).append(play["at"])
    starts = boundaries.get((1, "start"), [])
    finishes = boundaries.get((periods, "end"), [])
    inside = []
    for p in range(1,periods+1):
        # Prefer exact replay period markers. Observed play times bound a safe
        # interior when a period marker is missing from both public feeds.
        start_key, end_key = (p,"start"), (p,"end")
        opening = replay_periods.get(start_key) or official_interior.get(start_key)
        closing = replay_periods.get(end_key) or official_interior.get(end_key)
        plays_in_period = live_events.get(p, [])
        lower = max(opening) if opening else min(plays_in_period, default=None)
        upper = min(closing) if closing else max(plays_in_period, default=None)
        if lower is not None and upper is not None and lower <= upper:
            inside.append({"period":p, "start_ms":lower, "end_ms":upper})
    timing = {"game_period_bounds_ms": inside}
    if starts and finishes and max(finishes) > min(starts):
        stamps = [p["at"] for p in plays]
        start = min(round(tip.timestamp()*1000), *starts, *stamps)
        finish = max([*finishes, *stamps])
        timing.update(range_start_ms=(start-PAD)//STEP*STEP,
                      range_end_exclusive_ms=((finish+PAD+STEP-1)//STEP)*STEP,
                      final_buzzer_ms=max(finishes))
    return timing


def available(client, gid):
    _, result = client.hoop("play-replay", {"check": 1, "gameIds": gid})
    flag = result["tracking"][gid]
    if not isinstance(flag, bool):
        raise ValueError("Unexpected tracking eligibility")
    return flag


def hoop_plays(client, gid):
    _, data = client.hoop("game-pbp", {"gameId": gid}, allow_404=True)
    return [p for p in data.get("plays", []) if type(p.get("at")) is int]


def game_info(client, gid):
    page = client.nba("/game/" + gid + "/play-by-play")
    info = nba_game_info(gid, page)
    if info["final"]:
        info["available"] = available(client, gid)
        if info["available"]:
            info.update(period_timing(page, hoop_plays(client, gid)))
            if "final_buzzer_ms" not in info:
                raise ValueError("Public play-by-play has no valid start/final-buzzer timestamps; retry later")
    return info


def has_xy(coords):
    return isinstance(coords, list) and len(coords)>=2 and all(
        type(v) in (int,float) and math.isfinite(v) for v in coords[:2])


def has_player_and_ball(entities):
    return has_xy(entities.get("ball")) and any(k.isdecimal() and has_xy(v) for k,v in entities.items())


def in_period_counts(db, low, high, intervals):
    """Count paired samples inside game periods; do not credit warmup or breaks."""
    counts = {entry["period"]:0 for entry in intervals}
    for lo, paired, blob in db.execute("SELECT lo,paired,response FROM w WHERE lo>=? AND lo<? AND paired>0",
                                       (low,high)):
        hi = lo + STEP - 1
        for period in intervals:
            first, last = period["start_ms"],period["end_ms"]
            if hi < first or lo > last:
                continue
            if first <= lo and hi <= last:
                counts[period["period"]] += paired
            else:
                # A single 30-second window can straddle the opening tip or buzzer.
                frames = json.loads(gzip.decompress(blob))["response"]["frames"]
                counts[period["period"]] += sum(first <= f["t"] <= last and has_player_and_ball(f["f"])
                                                for f in frames)
    return counts


def validate_window(code, response, lo):
    if code == 404:
        if response.get("error") != "No tracking for this stretch":
            raise ValueError(f"Unexpected missing-window response at {lo}: {response!r}")
        return 0, 0, 0, None, None, None, None
    frames = response["frames"]
    if not isinstance(frames, list):
        raise ValueError("Invalid frames array")
    observed, paired = [], []
    for frame in frames:
        t, entities = frame["t"], frame["f"]
        if type(t) is not int or not lo <= t < lo+STEP or not isinstance(entities, dict):
            raise ValueError(f"Invalid frame at {lo}")
        if entities:
            observed.append(t)
        if has_player_and_ball(entities):
            paired.append(t)
    return (len(frames), len(observed), len(paired), min(observed,default=None), max(observed,default=None),
            min(paired,default=None),max(paired,default=None))


def fetch_archive(client, info, output, checkpoint, *, accept_partial=False):
    """A committed SQLite row is a resumable 30-second window."""
    gid = info["game_id"]
    low, high = info["range_start_ms"], info["range_end_exclusive_ms"]
    db = sqlite3.connect(checkpoint)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS w (lo INTEGER PRIMARY KEY, response BLOB,
            code INTEGER, frames INTEGER, observed INTEGER, paired INTEGER,
            first INTEGER, last INTEGER, first_pair INTEGER, last_pair INTEGER)""")
        seen = {r[0] for r in db.execute("SELECT lo FROM w")}
        while True:
            for lo in range(low, high, STEP):
                if lo in seen:
                    continue
                hi = lo + STEP-1
                code, body = client.hoop("play-replay", {"gameId":gid,"from":lo,"to":hi}, allow_404=True)
                counts = validate_window(code, body, lo)
                line = json.dumps({"from":lo,"to":hi,"http_status":code,"response":body},
                                  ensure_ascii=False, separators=(",",":")).encode()
                with db:
                    db.execute("INSERT INTO w VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (lo, gzip.compress(line,compresslevel=1,mtime=0), code, *counts))
                seen.add(lo)
            totals = db.execute("""SELECT count(*),sum(code=404),sum(frames),sum(observed),sum(paired),
                min(first),max(last),min(first_pair),max(last_pair) FROM w WHERE lo>=? AND lo<?""",
                                (low,high)).fetchone()
            windows, missing, frames, observed, paired, first, last, first_pair, last_pair = totals
            if paired == 0:
                with db:
                    db.execute("DELETE FROM w")
                return "pending: no simultaneous player and ball coordinates; rerun later"
            left = low-PAD if first-low < PAD else low
            right = high+PAD if high-last < PAD else high
            if (left,right) == (low,high):
                break
            low, high = left, right
        per_period = in_period_counts(db,low,high,info["game_period_bounds_ms"])
        if not any(per_period.values()):
            with db:
                db.execute("DELETE FROM w")
            return "pending: no paired player and ball coordinates within a game period; rerun later"
        both_ends = bool(per_period.get(1) and per_period.get(info["periods"]))
        if not accept_partial and not both_ends and time.time()*1000-info["final_buzzer_ms"] < 3*3600_000:
            with db:
                db.execute("DELETE FROM w")
            return "pending: newly finished replay lacks first- or final-period coverage; rerun later"
        assert windows == (high-low)//STEP
        stage = output.with_suffix(".part")
        with stage.open("wb") as raw, gzip.GzipFile(fileobj=raw,mode="wb",filename="",mtime=0,compresslevel=3) as out:
            for blob, in db.execute("SELECT response FROM w WHERE lo>=? AND lo<? ORDER BY lo",(low,high)):
                out.write(gzip.decompress(blob)+b"\n")
        with gzip.open(stage,"rb") as stored:
            if sum(1 for _ in stored) != windows:
                raise ValueError("Game file failed gzip/window count verification")
        with stage.open("rb") as raw:
            checksum = hashlib.file_digest(raw,"sha256").hexdigest()
        receipt = {**info,"range_start_ms":low,"range_end_exclusive_ms":high,"windows":windows,
                   "windows_404":missing,"frames":frames,"nonempty_frames":observed,"player_ball_frames":paired,
                   "in_period_player_ball_frames":sum(per_period.values()),"player_ball_frames_by_period":per_period,
                   "first_nonempty_ms":first,"last_nonempty_ms":last,"first_and_last_period_observed":bool(both_ends),
                   "bytes":stage.stat().st_size,"sha256":checksum,"file":output.name,
                   "retrieved_utc":dt.datetime.now(dt.timezone.utc).isoformat()}
        receipts = output.parent / "updates"
        receipts.mkdir(exist_ok=True)
        receipt_path = receipts / (gid+".json")
        temp = receipt_path.with_suffix(".tmp")
        temp.write_text(json.dumps(receipt,indent=2)+"\n",encoding="utf-8")
        temp.replace(receipt_path)
        stage.replace(output)
    finally:
        db.close()
    checkpoint.unlink()
    return f"saved {output} ({frames:,} frames; {paired:,} with a player and ball)"


def run(arguments=None, client=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Examples: --date 2026-11-28 --list | --from-date 2026-11-27 --to-date 2026-11-28 "
        "| --game-id 0022600064 --game-id 0022600065. Rerun to resume or check pending games."))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--date", type=dt.date.fromisoformat, help="one NBA schedule date, YYYY-MM-DD")
    group.add_argument("--from-date", type=dt.date.fromisoformat, help="first date of an inclusive range")
    group.add_argument("--game-id", action="append", type=game_id, help="preserved 10-digit NBA game ID; repeatable")
    parser.add_argument("--to-date", type=dt.date.fromisoformat, help="last date, required with --from-date")
    parser.add_argument("--list", action="store_true", help="show saved/final/eligibility status without downloading coordinates")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[1]/"data",
                        help="data root, default: the extracted bundle's data directory")
    args = parser.parse_args(arguments)
    if bool(args.from_date) != bool(args.to_date) or (args.from_date and args.to_date < args.from_date):
        parser.error("provide an ordered pair --from-date and --to-date")
    client = client or Client()
    ids = args.game_id or selected_games(client,args.date or args.from_date,args.date or args.to_date)
    data_dir = args.data_dir
    guard = None
    try:
        if not args.list:
            cache = data_dir/".download-cache"/"hoopology"
            cache.mkdir(parents=True,exist_ok=True)
            # Another process can read archives but cannot write the same checkpoint.
            guard = sqlite3.connect(cache/"session.sqlite",timeout=0)
            guard.execute("BEGIN IMMEDIATE")
        failures = 0
        for gid in dict.fromkeys(ids):
            name = gid+".windows.jsonl.gz"
            if any(p.is_file() for p in data_dir.glob("????-??/hoopology/"+name)):
                print(f"{gid} already saved"); continue
            try:
                info = game_info(client,gid)
                if not info["final"]:
                    message = "scheduled or in progress; rerun after the final"
                elif not info["available"]:
                    message = "no public replay listed"
                elif args.list:
                    message = "final; replay listed (coordinate contents unchecked)"
                else:
                    out = data_dir/info["season"]/"hoopology"/name
                    out.parent.mkdir(parents=True,exist_ok=True)
                    print(f"{gid} downloading {info['away']} at {info['home']}",flush=True)
                    message = fetch_archive(client,info,out,cache/(gid+".sqlite"))
                print(f"{gid} {message}",flush=True)
            except urllib.error.HTTPError as err:
                if err.code in (401,403,429):
                    raise
                print(f"{gid}: {err}",file=sys.stderr); failures += 1
            except (OSError,ValueError,KeyError,TypeError) as err:
                print(f"{gid}: {err}",file=sys.stderr); failures += 1
        if not ids:
            print("No NBA games on the selected dates.")
        return int(failures>0)
    finally:
        if guard is not None:
            guard.close()


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (OSError,sqlite3.Error,ValueError,KeyError) as exc:
        sys.exit(str(exc))

"""Collect finished NBA games and keep retrying unobserved periods on later nights."""
import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import zipfile
from zoneinfo import ZoneInfo

import nightly_courtsketch as courtsketch
import nightly_hoopology as hoopology
from download_courtsketch import season_for


BASELINE = "2026-27/nightly-baseline.json"
DAY = timedelta(days=1)
SOURCE_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, zipfile.BadZipFile)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, state):
    content = (json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    if path.is_file() and path.read_bytes() == content:
        return
    temp = path.with_suffix(".tmp")
    temp.write_bytes(content)
    temp.replace(path)


def missing(record):
    return sorted(set(range(1, record["periods"]+1)) - set(record["hoopology"]) - set(record["courtsketch"]))


def load_state(data):
    baseline = read(data / BASELINE)
    path = data / "nightly-tracking.json"
    state = read(path) if path.exists() else {
        "version": 1, "scanned_through": baseline["through"], "pending": {}, "completed": {}, "retry_after": {}}
    if state["version"] != 1:
        raise ValueError("Unknown nightly tracking state version")
    known = set(baseline["games"]) | set(state["completed"]) | set(state["pending"])
    for gid, original in baseline["games"].items():
        if gid not in state["completed"] and gid not in state["pending"] and missing(original):
            state["pending"][gid] = {**original, "missing": missing(original), "final": True}
    return path, state, known


def discover_games(state, known, end):
    cursor = date.fromisoformat(state["scanned_through"])
    current = min(cursor + DAY, end - 2*DAY)
    failed = []
    while current <= end:
        try:
            games = hoopology.discover(current, current)
            for gid, game_date in games.items():
                if not re.fullmatch(r"00\d{8}",gid) or date.fromisoformat(game_date) != current:
                    raise ValueError(f"Invalid schedule entry on {current}")
                if gid not in known:
                    state["pending"][gid] = {"date": game_date, "periods": 0, "final": False,
                                              "hoopology": [], "courtsketch": [], "missing": []}
                    known.add(gid)
            if current == cursor + DAY:
                cursor = current
        except SOURCE_ERRORS as exc:
            failed.append(current.isoformat())
            print(f"NBA schedule unavailable for {current}: {exc}", file=sys.stderr, flush=True)
            # Even a failure in the rolling lookback needs a durable retry.
            cursor = min(cursor, current - DAY)
        current += DAY
    state["scanned_through"] = cursor.isoformat()
    return failed


def hydrate_game(data, season, gid):
    """In a partial clone, materialize only archived data for this unresolved game."""
    root = data.parent
    prefix = f"{data.name}/{season}/"
    files = [f"hoopology/{gid}.windows.jsonl.gz", f"hoopology/updates/{gid}.json",
             f"games/{gid}.zip", f"hoopology-periods/{gid}/", f"courtsketch-periods/{gid}/"]
    result = subprocess.check_output(["git","-C",str(root),"ls-files","-z","--",*(prefix+f for f in files)])
    for item in result.split(b"\0"):
        if not item:
            continue
        relative = item.decode("utf-8")
        target = root / relative
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = target.with_suffix(".part")
        try:
            with stage.open("wb") as out:
                subprocess.run(["git","-C",str(root),"show","HEAD:"+relative],stdout=out,check=True)
            stage.replace(target)
        finally:
            stage.unlink(missing_ok=True)


def update_game(gid, record, data, cache, deferred, run_day, hydrate):
    problems = {}
    season = season_for(gid)
    season_dir = data / season
    try:
        info = hoopology.inspect_game(gid)
        if not info["final"]:
            record["status"] = "Waiting for NBA final"
            return problems
        if info["season"] != season or info["periods"] < 4:
            raise ValueError("Inconsistent NBA game season or final period count")
        record.update(final=True, periods=info["periods"], date=info["date"])
    except SOURCE_ERRORS as exc:
        problems["nba"] = str(exc)
        # A previously confirmed final can still be backfilled during an NBA outage.
        if not record["final"]:
            record["status"] = "Waiting for NBA final status"
            return problems
        info = {"game_id":gid, "date":record["date"], "final":True, "periods":record["periods"], "season":season}
    if hydrate:
        hydrate_game(data, season, gid)
    if "hoopology" not in deferred and missing(record):
        try:
            observed = hoopology.fetch_hoop(gid, info, season_dir, cache/"hoopology",
                                            record["hoopology"], wanted=missing(record))
            record["hoopology"] = sorted(observed)
        except hoopology.SourceDeferred as exc:
            deferred.add("hoopology")
            record["hoopology"] = sorted(set(record["hoopology"]) | exc.periods)
            print(f"Hoopology deferred: {exc}",flush=True)
        except SOURCE_ERRORS as exc:
            problems["hoopology"] = str(exc)
        record["hoopology"] = sorted(hoopology.stored_periods(gid,season_dir,record["hoopology"]))
    wanted = missing(record)
    if wanted and "courtsketch" not in deferred:
        record["last_courtsketch_attempt"] = run_day
        found = {}
        try:
            found = courtsketch.fetch_periods(gid, info.get("game_period_bounds_ms",[]), wanted, season_dir,
                                               cache, final_confirmed=True)
        except courtsketch.SourceDeferred as exc:
            deferred.add("courtsketch")
            found = exc.completed
            print(f"CourtSketch deferred: {exc}",flush=True)
        except SOURCE_ERRORS as exc:
            problems["courtsketch"] = str(exc)
        if found:
            record["courtsketch"] = sorted(set(record["courtsketch"]) | set(found))
            record.setdefault("courtsketch_files", {}).update({str(p):path for p,path in found.items()})
    record["missing"] = missing(record)
    record["status"] = "Awaiting coordinates" if record["missing"] else "Covered"
    return problems


def sync_cooldowns(state, cache, restore):
    now = time.time()
    for source in ("hoopology","courtsketch"):
        path = cache / source / "retry-after.txt"
        saved = state["retry_after"].get(source,0)
        local = float(path.read_text()) if path.is_file() else 0
        until = max(local,saved)
        if until <= now:
            state["retry_after"].pop(source,None)
        else:
            state["retry_after"][source] = until
            if restore and local < until:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(until),encoding="ascii")


def run(data, end, max_minutes, hydrate=False):
    path, state, known = load_state(data)
    cache = data / ".download-cache"
    sync_cooldowns(state,cache,restore=True)
    deferred = set(state["retry_after"])
    failed_dates = discover_games(state, known, end)
    save(path,state)
    # One collector at a time. On quota, every unfinished game keeps its place.
    due = sorted(state["pending"],key=lambda gid: (state["pending"][gid].get("last_courtsketch_attempt",""),
                                                    state["pending"][gid]["date"],gid))
    deadline = time.monotonic() + max_minutes*60
    completed = 0
    errors = []
    for gid in due:
        if time.monotonic() >= deadline:
            print("Collection time budget reached; remaining games stay pending.",flush=True)
            break
        record = state["pending"][gid]
        problems = update_game(gid,record,data,cache,deferred,end.isoformat(),hydrate)
        if problems:
            record["last_errors"] = {source:message[:300] for source,message in problems.items()}
            errors.append(gid)
            print(f"{gid} source errors: {problems}",file=sys.stderr,flush=True)
        else:
            record.pop("last_errors",None)
        if record["final"] and record["periods"] and not missing(record):
            state["completed"][gid] = state["pending"].pop(gid)
            completed += 1
        sync_cooldowns(state,cache,restore=False)
        save(path,state)
        print(f"{gid} {record['status']}; missing periods {record['missing']}",flush=True)
    line = (f"Archive summary through {end}: {completed} newly covered games, "
            f"{len(state['pending'])} pending, {len(failed_dates)} schedule errors, "
            f"{len(errors)} games with source errors.")
    print(line,flush=True)
    return int(bool(failed_dates or errors))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data-dir",type=Path,default=Path(__file__).resolve().parents[1]/"data")
    cli.add_argument("--through",type=date.fromisoformat,help="Last NBA schedule date to scan (default: yesterday Central)")
    cli.add_argument("--max-minutes",type=int,default=90,help="Stop starting new games after this many minutes")
    cli.add_argument("--hydrate-tracked",action="store_true",help="Restore retrying games' existing files in a sparse Git checkout")
    args = cli.parse_args()
    last_day = args.through or (datetime.now(ZoneInfo("America/Chicago")).date()-DAY)
    sys.exit(run(args.data_dir.resolve(),last_day,args.max_minutes,args.hydrate_tracked))

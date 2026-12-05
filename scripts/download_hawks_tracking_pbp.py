"""Archive CourtSketch's full-game team and player statistics for the 12 Hawks tracking gaps."""

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
SEASON = "00225"
SITE = "https://www.courtsketch.com"
SET_URL = f"{SITE}/api/tracking-pbp/{SEASON}"
DEFINITIONS_URL = f"{SITE}/tracking-pbp"
INVENTORY = ROOT / "data/2025-26/hawks-recovery-inventory.csv"


def atomic_bytes(path, body, replace=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(body)
        if replace:
            os.replace(temp, path)
        else:
            try:
                os.link(temp, path)
            except FileExistsError:
                pass
    finally:
        temp.unlink(missing_ok=True)


def save_json(path, doc, replace):
    body = json.dumps(doc, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    atomic_bytes(path, body.encode("utf-8"), replace)


def fetch(url, cache, refresh):
    name = hashlib.sha256(url.encode()).hexdigest()
    path = cache / f"{name}.gz"
    if refresh or not path.exists():
        request = Request(url, headers={"User-Agent": "NBA-tracking-archive/1.0"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=60) as response:
                    body = response.read()
                break
            except HTTPError as exc:
                if attempt == 2 or (exc.code != 429 and exc.code < 500):
                    raise
                retry_after = exc.headers.get("Retry-After", "")
                if retry_after and not retry_after.isdigit():
                    raise
                time.sleep(max(int(retry_after or 0), 2 ** (attempt + 1)))
        atomic_bytes(path, gzip.compress(body))
    else:
        body = gzip.decompress(path.read_bytes())
    collected = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return body, {"url": url, "retrieved_utc": collected.isoformat(timespec="seconds"),
                  "sha256": hashlib.sha256(body).hexdigest()}


def embedded_json(body, script_id):
    found = re.search(rb'<script\b[^>]*\bid="' + script_id + rb'"[^>]*>(.*?)</script>', body, re.S)
    if not found:
        raise ValueError(f"Page is missing embedded data {script_id!r}")
    return json.loads(found[1])


def game_history(who, identifier, get):
    params = {"set": SEASON, "who": who, who: identifier, "split": "all", "garbage": "all"}
    url = f"{SITE}/api/tracking-pbp/games?{urlencode(params)}"
    body, source = get(url)
    doc = json.loads(body)
    if any(doc["request"].get(k) != v for k, v in params.items()):
        raise ValueError(f"{url}: response does not match the requested filters")
    rows = {row["game_id"]: row for row in doc["games"]}
    if len(rows) != len(doc["games"]):
        raise ValueError(f"{url}: duplicate game IDs in by-game statistics")
    return identifier, (rows, source)


def load_box(game_id, get):
    body, source = get(f"https://www.nba.com/game/{game_id}/box-score")
    game = embedded_json(body, b"__NEXT_DATA__")["props"]["pageProps"]["game"]
    if game["gameId"] != game_id or int(game["gameStatus"]) != 3:
        raise ValueError(f"{game_id}: NBA box score is missing or the game is not final")
    return game_id, (game, source)


def check_stats(stats, context, required):
    if not stats or any(type(v) not in (int, float) and v is not None for v in stats.values()):
        raise ValueError(f"{context}: invalid statistics")
    if any(type(stats.get(k)) not in (int, float) for k in required):
        raise ValueError(f"{context}: incomplete statistics")


def game_document(entry, catalog, box, team_tables, player_tables):
    gid, date = entry["game_id"], entry["game_date"]
    away, home = entry["matchup"].split(" @ ")
    meta, meta_source = catalog
    nba, box_source = box
    if ((meta["game_id"], meta["date"], meta["away"], meta["home"]) != (gid, date, away, home)
            or nba["gameCode"].split("/")[0] != date.replace("-", "")):
        raise ValueError(f"{gid}: game ID, date or matchup disagrees with the inventory")

    teams = {}
    appeared = set()
    for role, code, opp in [("away", away, home), ("home", home, away)]:
        info = nba[role + "Team"]
        team_rows, team_source = team_tables[code]
        row = team_rows[gid]
        if (info["teamTricode"] != code or int(info["score"]) != meta[role + "_score"]
                or (row["game_id"], row["date"], row["opp"]) != (gid, date, opp)):
            raise ValueError(f"{gid}: inconsistent team statistics or box score for {code}")
        for side in ("offense", "defense"):
            stats = row[side]
            check_stats(stats, f"{gid}/{code}/{side}", ["possessions", "points", "drives", "passes_sum"])
            if any(stats[k] <= 0 for k in ("possessions", "points", "drives", "passes_sum")):
                raise ValueError(f"{gid}/{code}/{side}: empty tracking statistics")

        players = []
        for person in info["players"]:
            minutes = person["statistics"]["minutes"]
            if not minutes:
                continue
            pid = int(person["personId"])
            if pid in appeared:
                raise ValueError(f"{gid}: duplicate box score player {pid}")
            appeared.add(pid)
            rows, source = player_tables[pid]
            player_row = rows.get(gid)
            if not player_row or (player_row["date"], player_row["team"], player_row["opp"]) != (date, code, opp):
                raise ValueError(f"{gid}: missing or mismatched {code} player line for {pid}")
            stats = player_row["player"]
            check_stats(stats, f"{gid}/{pid}", ["fga", "off_poss", "touches"])
            players.append({"player_id": pid, "name": f"{person['firstName']} {person['familyName']}",
                            "box_score_minutes": minutes, "source": source, "stats": stats})
        if len(players) < 5:
            raise ValueError(f"{gid}/{code}: incomplete participant list")
        teams[code] = {"nba_team_id": info["teamId"], "nba_score": int(info["score"]), "source": team_source,
                       "offense": row["offense"], "defense": row["defense"], "players": players}

    differences = {}
    for code, opp in [(away, home), (home, away)]:
        offense, defense = teams[code]["offense"], teams[opp]["defense"]
        keys = sorted(k for k in offense.keys() | defense.keys() if k not in offense or k not in defense or offense[k] != defense[k])
        if keys:
            differences[code] = keys
    points = {code: {"tracking_pbp_points": t["offense"]["points"], "nba_score": t["nba_score"]}
              for code, t in teams.items() if t["offense"]["points"] != t["nba_score"]}
    return {"game_id": gid, "date": date, "away": away, "home": home, "season_set": SEASON,
            "filters": {"split": "all", "garbage": "all"}, "catalog": meta,
            "sources": {"catalog": meta_source, "nba_box_score": box_source}, "teams": teams,
            "offense_vs_opponent_defense_differing_fields": differences, "points_vs_score_differences": points}


def collect_games(entries, get):
    season, source = get(SET_URL)
    table = json.loads(season)["games"]
    season_rows = [dict(zip(table["fields"], row, strict=True)) for row in table["rows"]]
    catalog = {row["game_id"]: row for row in season_rows}
    if len(catalog) != len(season_rows):
        raise ValueError("Duplicate game in season catalog")
    with ThreadPoolExecutor(max_workers=2) as pool:
        boxes = dict(pool.map(lambda e: load_box(e["game_id"], get), entries))
        teams, players = set(), set()
        for nba, _ in boxes.values():
            for key in ("awayTeam", "homeTeam"):
                teams.add(nba[key]["teamTricode"])
                players.update(p["personId"] for p in nba[key]["players"] if p["statistics"]["minutes"])
        team_tables = dict(pool.map(lambda code: game_history("team", code, get), sorted(teams)))
        player_tables = dict(pool.map(lambda pid: game_history("player", pid, get), sorted(players)))

    return [game_document(e, (catalog[e["game_id"]], source), boxes[e["game_id"]], team_tables, player_tables)
            for e in entries]


def validate_saved(path, entry=None):
    try:
        doc = json.loads(path.read_bytes())
        if entry is None:
            valid = doc["set"]["set"] == SEASON and bool(doc["fields"]) and bool(doc["definitions"])
        else:
            away, home = entry["matchup"].split(" @ ")
            teams = doc["teams"]
            valid = ((doc["game_id"], doc["date"], doc["away"], doc["home"], doc["season_set"]) ==
                     (entry["game_id"], entry["game_date"], away, home, SEASON) and set(teams) == {away, home})
            for team in teams.values():
                for side in ("offense", "defense"):
                    check_stats(team[side], path, ["possessions", "points", "drives", "passes_sum"])
                valid = valid and len(team["players"]) >= 5
                for player in team["players"]:
                    check_stats(player["stats"], path, ["fga", "off_poss", "touches"])
        if not valid:
            raise ValueError("unexpected metadata or empty data")
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"Invalid existing {path}. Restore it or run with --refresh.") from exc


def collect(data_dir, cache, refresh):
    with INVENTORY.open(encoding="utf-8-sig", newline="") as handle:
        entries = list(csv.DictReader(handle))
    ids = {e["game_id"] for e in entries}
    if len(ids) != 12 or len(entries) != 12 or any("ATL" not in e["matchup"].split(" @ ") for e in entries):
        raise ValueError("Expected the 12 unique Hawks games listed by the recovery inventory")

    folder = data_dir / "2025-26/courtsketch-tracking-pbp"
    pending = []
    for entry in entries:
        path = folder / "games" / (entry["game_id"] + ".json")
        if refresh or not path.exists():
            pending.append(entry)
        else:
            validate_saved(path, entry)
    definitions_path = folder / "definitions.json"
    need_definitions = refresh or not definitions_path.exists()
    if not need_definitions:
        validate_saved(definitions_path)
    if not pending and not need_definitions:
        print("All 12 games and their definitions are already present.")
        return

    def get(url):
        return fetch(url, cache, refresh)

    if need_definitions:
        body, source = get(DEFINITIONS_URL)
        meta = embedded_json(body, b"tp-boot")["meta"]
        definitions = {"source": source, "exported_at": meta["exported_at"], "credit": meta["credit"],
                       "set": next(s for s in meta["sets"] if s["set"] == SEASON), "fields": meta["fields"],
                       "definitions": meta["definitions"], "filters": {"split": "all", "garbage": "all"}}
        save_json(definitions_path, definitions, refresh)
        validate_saved(definitions_path)
    if pending:
        docs = collect_games(pending, get)
        for entry, doc in zip(pending, docs, strict=True):
            path = folder / "games" / (doc["game_id"] + ".json")
            save_json(path, doc, refresh)
            validate_saved(path, entry)
        appearances = sum(len(t["players"]) for d in docs for t in d["teams"].values())
        print(f"Saved {len(docs)} games with {appearances} player lines.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--cache-dir", type=Path, help="Directory for cached publisher responses")
    parser.add_argument("--refresh", action="store_true", help="Refetch the source responses before rebuilding")
    args = parser.parse_args()
    cache = args.cache_dir or args.data_dir / ".download-cache/hawks-tracking-pbp"
    collect(args.data_dir, cache, args.refresh)


if __name__ == "__main__":
    main()

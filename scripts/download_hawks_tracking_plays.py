"""Archive the CourtSketch Tracking PBP team drilldowns for the Hawks recovery inventory."""
import argparse
from contextlib import ExitStack
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

from download_courtsketch import BASE, Client, DEFAULT_DATA, single_writer


# The team-level "plays behind this number" drilldowns in the public Tracking PBP UI.
# Some are filtered views of the same source records. The play-type tab is absent in 00225.
FAMILIES = {
    "shots": ("x", "nxok", "nx", "open3", "contested", "rimalone", "rimhelp", "miss"),
    "potential_assists": ("pa2", "pa2t", "pa2nx", "pa2d", "kick", "dd"),
    "possessions": ("adv", "mchg", "bm"),
    "drives": ("drives",),
}
SIDES = ("offense", "defense")
SOURCE = "https://www.courtsketch.com/tracking-pbp"


def json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def save(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as out:
        temp = Path(out.name)
    try:
        temp.write_bytes(content)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def route_for(game, side, key):
    return "/tracking-pbp/plays?" + urlencode({
        "set": "00225", "split": "all", "garbage": "all", "who": "team", "team": "ATL",
        "side": side, "key": key, "date_from": game["game_date"], "date_to": game["game_date"],
    })


def check_response(body, game, side, key):
    request = body["request"]
    for field, value in {"set": "00225", "who": "team", "team": "ATL", "split": "all",
                         "key": key, "side": side, "hits": False}.items():
        if request[field] != value:
            raise ValueError(f"Unexpected echoed request for {game['game_id']}, {side}, {key}")
    rows = body["rows"]
    if not isinstance(rows, list) or len(rows) != body["total"] or len(rows) != body["sample"]:
        raise ValueError(f"Incomplete unfiltered play list for {game['game_id']}, {side}, {key}")
    if body["hits"] is not None and body["hits"] != sum(r.get("hit") is True for r in rows):
        raise ValueError(f"Incorrect hit count for {game['game_id']}, {side}, {key}")
    teams = set(game["matchup"].split(" @ "))
    opponent_side = "defense" if side == "offense" else "offense"
    opponent = (teams - {"ATL"}).pop()
    for row in rows:
        if (row["game_id"] != game["game_id"] or row["date"] != game["game_date"]
                or row[side] != "ATL" or row[opponent_side] not in (opponent, "nan", "", None)):
            raise ValueError(f"Unexpected play from another game or side in {game['game_id']}, {side}, {key}")


def fetch_query(client, cache, game, side, key):
    route = route_for(game, side, key)
    url = BASE + route
    path = cache / f"{game['game_id']}-{side}-{key}.json.gz"
    if path.exists():
        envelope = json.loads(gzip.decompress(path.read_bytes()))
        if envelope["url"] != url:
            raise ValueError(f"Unexpected URL in {path}")
    else:
        response = json.loads(client.fetch(route))
        envelope = {"url": url, "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "response": response}
    check_response(envelope["response"], game, side, key)
    if not path.exists():
        save(path, gzip.compress(json_bytes(envelope), mtime=0))
    return envelope


def collect_game(game, client, cache):
    records = {family: [] for family in FAMILIES}
    queries = []
    for family, keys in FAMILIES.items():
        by_payload = {}
        for side in SIDES:
            for key in keys:
                envelope = fetch_query(client, cache, game, side, key)
                body = envelope["response"]
                query = {
                    "family": family, "url": envelope["url"], "retrieved_utc": envelope["retrieved_utc"],
                    "response_metadata": {k: v for k, v in body.items() if k != "rows"},
                    "response_sha256": hashlib.sha256(json_bytes(body)).hexdigest(), "row_indices": [],
                    "hit_by_position": {},
                }
                for position, source in enumerate(body["rows"]):
                    row = source.copy()
                    if "hit" in row:
                        query["hit_by_position"][str(position)] = row.pop("hit")
                    identity = json_bytes(row)
                    if identity not in by_payload:
                        by_payload[identity] = len(records[family])
                        records[family].append(row)
                    query["row_indices"].append(by_payload[identity])
                queries.append(query)
    return {"schema_version": 1, **game, "source": SOURCE, "records": records, "queries": queries}


def verify_game(doc, game):
    if doc["schema_version"] != 1 or doc["source"] != SOURCE or any(doc[k] != v for k, v in game.items()):
        raise ValueError(f"Conflicting game header for {game['game_id']}")
    expected = {(family, side, key) for family, keys in FAMILIES.items() for side in SIDES for key in keys}
    seen = {family: set() for family in FAMILIES}
    for query in doc["queries"]:
        family = query["family"]
        meta = query["response_metadata"]
        side, key = meta["request"]["side"], meta["request"]["key"]
        if (family, side, key) not in expected or query["url"] != BASE + route_for(game, side, key):
            raise ValueError(f"Unexpected or repeated play query for {game['game_id']}")
        expected.remove((family, side, key))
        indices = query["row_indices"]
        hits = query["hit_by_position"]
        if any(type(i) is not int or not 0 <= i < len(doc["records"][family]) for i in indices):
            raise ValueError(f"Invalid row reference for {game['game_id']}")
        rows = [doc["records"][family][i].copy() for i in indices]
        for position, value in hits.items():
            if str(int(position)) != position or not 0 <= int(position) < len(rows):
                raise ValueError(f"Invalid hit reference for {game['game_id']}")
            rows[int(position)]["hit"] = value
        seen[family].update(indices)
        body = {**meta, "rows": rows}
        check_response(body, game, side, key)
        if hashlib.sha256(json_bytes(body)).hexdigest() != query["response_sha256"]:
            raise ValueError(f"Reconstructed response digest mismatch for {game['game_id']}, {side}, {key}")
    if expected or set(doc["records"]) != set(FAMILIES):
        raise ValueError(f"Missing drilldowns or families for {game['game_id']}")
    if not any(seen.values()):
        raise ValueError(f"No play records for {game['game_id']}")
    for family, rows in doc["records"].items():
        if len(seen[family]) != len(rows) or len({json_bytes(row) for row in rows}) != len(rows):
            raise ValueError(f"Orphan or duplicate records in {game['game_id']}, {family}")


def coverage(games):
    return {
        "schema_version": 1, "source": SOURCE, "season_set": "00225",
        "scope": "All 18 public team play drilldowns with the ATL offense and ATL defense filters on each target game date, including garbage time. Each query returned its full reported sample. These filters can differ from the opposing team's mirrored views if a source record lacks a team label. The rows cover measured events and contain no frame-level player or ball XYZ.",
        "families": FAMILIES, "game_count": len(games), "query_count": sum(g["queries"] for g in games),
        "nonempty_queries": sum(g["nonempty_queries"] for g in games),
        "max_rows_per_query": max(g["max_rows_per_query"] for g in games),
        "rows_missing_opponent_label": sum(g["rows_missing_opponent_label"] for g in games),
        "record_totals": {f: sum(g["record_counts"][f] for g in games) for f in FAMILIES},
        "shot_crosscheck_source": "data/2025-26/shot-location-fallback/public-pbp-shot-locations.csv",
        "shot_crosscheck": "Counts unique NBA field-goal action numbers. A matching shot agrees on game, action number, shooting team, shooter, period and made/missed result.",
        "shot_crosscheck_totals": {k: sum(g["shot_crosscheck"][k] for g in games) for k in games[0]["shot_crosscheck"]},
        "record_format": "Each games/<game_id>.json.gz stores unique source row payloads in records[family]. Query row_indices reproduce source order, including repeated observations. For each hit_by_position entry, add its hit value to the row at that zero-based position in the query. All other source fields, nulls and sentinels are retained. response_metadata contains the rest of the source response. response_sha256 hashes the reconstructed JSON encoded as UTF-8, sorted keys, compact separators, unescaped Unicode.",
        "interpretation": "Potential assists are passes leading to shot attempts. CourtSketch infers touches from positions for this regular season. A shot and the pass preceding it can share an action number across families. Multiple drives can share a possession. Possession counts are the union of the measured half-court crossings, live half-court matchup changes and ball-movement views. Counts across families are not distinct plays.",
        "games": games,
    }


def run(data_dir, cache, verify_only):
    season = data_dir / "2025-26"
    def input_file(relative):
        candidate = season / relative
        return candidate if candidate.is_file() else DEFAULT_DATA / "2025-26" / relative

    with input_file("hawks-recovery-inventory.csv").open(encoding="utf-8-sig", newline="") as handle:
        targets = [{k: row[k] for k in ("game_id", "game_date", "matchup")} for row in csv.DictReader(handle)]
    if not targets or len({game["game_id"] for game in targets}) != len(targets):
        raise ValueError("Expected unique game IDs in the Hawks recovery inventory")
    nba_shots = {}
    with input_file("shot-location-fallback/public-pbp-shot-locations.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            shots = nba_shots.setdefault(row["gameId"], {})
            action = int(row["actionNumber"])
            if action in shots:
                raise ValueError(f"Duplicate NBA shot action {action} in {row['gameId']}")
            shots[action] = (row["team"], int(row["playerId"]), int(row["period"]), row["shotResult"] == "Made")
    dest = season / "courtsketch-tracking-plays"
    ledger = []
    client = None if verify_only else Client(cache)
    for game in targets:
        relative = f"games/{game['game_id']}.json.gz"
        path = dest / relative
        if path.is_file() or verify_only:
            doc = json.loads(gzip.decompress(path.read_bytes()))
            verify_game(doc, game)
        else:
            doc = collect_game(game, client, cache)
            verify_game(doc, game)
            save(path, gzip.compress(json_bytes(doc), mtime=0))
        counts = {family: len(doc["records"][family]) for family in FAMILIES}
        attempts = nba_shots[game["game_id"]]
        matched = {r["an"] for r in doc["records"]["shots"]
                   if attempts.get(r["an"]) == (r["offense"], r["shooter"], r["period"], r["made"])}
        query_lengths = [len(q["row_indices"]) for q in doc["queries"]]
        teams = set(game["matchup"].split(" @ "))
        missing_opponents = sum({r["offense"], r["defense"]} != teams
                                for rows in doc["records"].values() for r in rows)
        ledger.append({**game, "file": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                       "queries": len(query_lengths), "nonempty_queries": sum(n > 0 for n in query_lengths),
                       "max_rows_per_query": max(query_lengths), "record_counts": counts,
                       "rows_missing_opponent_label": missing_opponents,
                       "shot_crosscheck": {"nba_attempts": len(attempts), "matched_attempts": len(matched)}})
        print(f"{game['game_id']}: {counts}", flush=True)
    report = json.dumps(coverage(ledger), ensure_ascii=False, indent=2) + "\n"
    ledger_file = dest / "coverage.json"
    if verify_only:
        if json.loads(ledger_file.read_bytes()) != json.loads(report):
            raise ValueError("Coverage ledger does not match the saved games")
    else:
        save(ledger_file, report.encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA,
                        help="Destination data directory. Missing input CSVs are read from the repository.")
    parser.add_argument("--cache-dir", type=Path, help="Source response cache; defaults under data/.download-cache.")
    parser.add_argument("--verify-only", action="store_true", help="Verify all response digests and the coverage ledger offline.")
    args = parser.parse_args()
    if args.verify_only:
        run(args.data_dir, None, True)
        return
    default_cache = args.data_dir / ".download-cache" / "hawks-tracking-plays"
    cache = args.cache_dir or default_cache
    # The destination and a shared custom cache each have one writer, even across separate invocations.
    with ExitStack() as locks:
        for directory in sorted({default_cache.resolve(), cache.resolve()}):
            locks.enter_context(single_writer(directory))
        run(args.data_dir, cache, False)


if __name__ == "__main__":
    main()

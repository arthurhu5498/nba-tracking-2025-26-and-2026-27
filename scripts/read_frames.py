"""Print observed player/ball positions from one archived game in feet."""
import argparse
import gzip
import heapq
from itertools import groupby
import json
import math
from operator import itemgetter
from pathlib import Path
import re
import sys
import zipfile


def pair(point):
    return (isinstance(point, list) and len(point) >= 2 and
            all(type(v) in (int, float) and math.isfinite(v) for v in point[:2]))


def coordinates(point, scale):
    return [v / scale if type(v) in (int, float) and math.isfinite(v) else None for v in point[:3]]


def hoopology(path):
    with gzip.open(path,"rt",encoding="utf-8") as f:
        for line in f:
            for moment in json.loads(line)["response"].get("frames",[]):
                entities = moment["f"]
                yield moment["t"], entities.get("ball"), entities, 12


def courtsketch(path):
    with zipfile.ZipFile(path) as game:
        members = sorted((n for n in game.namelist() if n.startswith("frames/") and n.endswith(".json")),
                         key=lambda n: int(Path(n).stem.split("-")[0]))
        for member in members:
            frames = json.loads(game.read(member))
            for row,t in enumerate(frames["t"]):
                yield t,frames["ball"][row],{gid:pts[row] for gid,pts in frames["players"].items()},12


def source_moments(season, gid, source):
    """Read regular and supplemental archives for the chosen provider as one timeline."""
    if source == "hoopology":
        regular = season / "hoopology" / (gid + ".windows.jsonl.gz")
        pattern, reader = "Q*.windows.jsonl.gz", hoopology
    else:
        regular = season / "games" / (gid + ".zip")
        pattern, reader = "Q*.zip", courtsketch
    supplements = sorted((season / (source + "-periods") / gid).glob(pattern))
    paths = ([regular] if regular.is_file() else []) + supplements
    if not paths:
        raise ValueError(f"No {source} tracking files for game {gid}")
    timestamp = itemgetter(0)
    ordered = heapq.merge(*(reader(path) for path in paths), key=timestamp)
    for _, frames in groupby(ordered, key=timestamp):
        # Prefer an original paired frame if available. An empty base frame
        # must not shadow the usable supplement for that same timestamp.
        for frame in frames:
            _, ball, players, _ = frame
            if pair(ball) and any(pid.isdecimal() and pair(pos) for pid,pos in players.items()):
                yield frame
                break


def neil_rows(source):
    with gzip.open(source, "rt", encoding="utf-8") as stream:
        for line in stream:
            x = json.loads(line)
            players = {}
            for side in ("home_players", "away_players", "other_players"):
                for player in x.get(side, []):
                    if player.get("player_id") is not None:
                        players[str(player["player_id"])] = player.get("xyz")
            yield x["timestamp_ms"], (x.get("ball") or {}).get("xyz"), players, 1


def neil(season, gid):
    published = season / "NBA-2025-26-Available-Tracking"
    if published.is_dir():
        files = list((published / "games").glob(f"*/{gid}/tracking.jsonl.gz"))
        if len(files) != 1:
            raise ValueError(f"No unique normalized tracking file for game {gid}")
        yield from neil_rows(files[0])
        return
    with zipfile.ZipFile(published.with_suffix(".zip")) as games:
        hits = [n for n in games.namelist() if n.endswith(f"/{gid}/tracking.jsonl.gz")]
        if len(hits) != 1:
            raise ValueError(f"No unique normalized tracking file for game {gid}")
        with games.open(hits[0]) as member:
            yield from neil_rows(member)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["hoopology","courtsketch","neil"],required=True)
    parser.add_argument("--game",required=True,help="NBA game ID, including leading zeros")
    parser.add_argument("--count",type=int,default=1,help="number of frames with ball and at least one player")
    parser.add_argument("--data-dir",type=Path,default=Path(__file__).resolve().parents[1]/"data")
    args=parser.parse_args()
    if not re.fullmatch(r"[0-9]{10}",args.game) or args.count<=0:
        parser.error("Supply a ten-digit game ID and a positive count.")
    year=2000+int(args.game[3:5])
    season=args.data_dir/f"{year}-{(year+1)%100:02d}"
    moments = neil(season,args.game) if args.source == "neil" else source_moments(season,args.game,args.source)
    shown=0
    for t,ball,raw,scale in moments:
        if not pair(ball):continue
        players={gid:coordinates(pos,scale) for gid,pos in raw.items() if gid.isdecimal() and pair(pos)}
        if not players:continue
        print(json.dumps({"game_id":args.game,"timestamp_ms":t,"units":"feet","ball":coordinates(ball,scale),
                          "players":players},separators=(",",":")))
        shown+=1
        if shown==args.count:break
    if not shown:
        raise ValueError("No frames with both a ball and an identified player were found.")


if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,KeyError,zipfile.BadZipFile) as exc:
        sys.exit(str(exc))

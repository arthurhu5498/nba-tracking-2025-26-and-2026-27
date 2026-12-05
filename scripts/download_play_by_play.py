"""Save the NBA's published event-level play-by-play for one or more final games."""
import argparse
from contextlib import closing
import datetime
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.request import Request, urlopen


def download(game_id, data_dir):
    year = 2000 + int(game_id[3:5])
    season = f"{year}-{(year+1)%100:02d}"
    folder = data_dir / season / "play-by-play"
    target = folder / f"{game_id}.json"
    if target.is_file():
        if json.loads(target.read_bytes()).get("gameId") != game_id:
            raise ValueError(f"Unexpected game ID in existing file {target}")
        print(f"Already present: {target}")
        return
    url = f"https://www.nba.com/game/{game_id}/play-by-play"
    request = Request(url, headers={"Accept": "text/html", "User-Agent": "NBA-tracking-personal-archive/1.0"})
    with urlopen(request, timeout=30) as response:
        page = response.read().decode("utf-8")
    match = re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not match:
        raise ValueError(f"{game_id}: the game page does not expose the expected data")
    props = json.loads(match[1])["props"]["pageProps"]
    game = props["game"]
    if game["gameId"] != game_id or int(game["gameStatus"]) != 3:
        raise ValueError(f"{game_id}: the NBA has not confirmed a final for this ID")
    actions = (props.get("playByPlay") or {}).get("actions")
    if not actions:
        raise ValueError(f"{game_id}: no play-by-play events were published on the game page")
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"gameId":game_id, "sourceUrl":url, "dataType":"NBA event-level play-by-play",
           "retrievedUTC":datetime.datetime.now(datetime.timezone.utc).isoformat(), "actions":actions}
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False, suffix=".part", encoding="utf-8", newline="\n") as handle:
        temp = Path(handle.name)
        try:
            json.dump(doc, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
        except BaseException:
            handle.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        cache = data_dir/".download-cache"/"nba-pbp"
        cache.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(cache/"publish.sqlite",timeout=30)) as guard:
            guard.execute("BEGIN IMMEDIATE")
            if target.exists():
                if json.loads(target.read_bytes()).get("gameId") != game_id:
                    raise ValueError(f"Conflicting file already present at {target}")
                print(f"Already present: {target}")
                return
            temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    print(f"Saved {len(actions)} events to {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game_ids", nargs="+", metavar="GAME_ID", help="Ten-digit NBA game ID.")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    args = parser.parse_args()
    for gid in dict.fromkeys(args.game_ids):
        if not re.fullmatch(r"00[12456]\d{7}", gid):
            parser.error(f"Expected a 10-digit NBA game ID: {gid}")
        download(gid, args.data_dir)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, sqlite3.Error) as exc:
        sys.exit(str(exc))

Hoopology replay tracking, 2026–27

The collection covers the 286 NBA regular-season games scheduled through
November 28, 2026. Hoopology listed 278 replays for the 281 games played
through November 27. It also listed five November 28 games before tipoff.
Each of those five is checked for final NBA status and actual postgame replay
frames before it is counted as saved. Three earlier games were unavailable.
availability.json records the replay listings. inventory.csv lists saved
archives, source gaps and the SHA-256 checksum of each file. STATUS.txt in
the season folder reports collection progress. verification-snapshot.json records the checks for the 278 archived games in this release.

Each GAME_ID.windows.jsonl.gz contains gzip-compressed JSON Lines. Each
line records one request's inclusive from/to Unix millisecond timestamps,
the HTTP status, and the public JSON response. Successful responses
contain a player dictionary and an array of frames. A frame has timestamp t
and a dictionary f keyed by player ID or ball, with coordinate triples.
Coordinates retain the source's decimal precision in inches relative to
midcourt. The ball's third coordinate is height. Some frames contain
off-court observations, lack the ball, or have an empty entity dictionary.

The acquisition covers consecutive 30-second windows. Through November 25,
bounds use the scheduled tip, indexed play times and the first and last
CourtSketch frames. For November 27–28, bounds use the NBA's scheduled tip,
official period clocks and the replay's timestamped play-by-play through
the final period including overtime. Each range adds at least two minutes
on both sides and extends further if tracked entities reach the margin.
Start and end times for every saved game are in inventory.csv.
The source can return HTTP 404 for a stretch with no tracking. Those
responses are included so that a reader can inspect the coverage. The
archive is scoped to the game and its observed boundaries. Independent
records of pregame or postgame activity outside that span may exist.

For example, to read observed frames from one game in Python:

    import gzip, json
    with gzip.open("0022600001.windows.jsonl.gz", "rt", encoding="utf-8") as f:
        for line in f:
            window = json.loads(line)
            for frame in window["response"].get("frames", []):
                positions = frame["f"]
                ball = positions.get("ball")

Sources

https://hoopologyviz.com/replay
https://www.courtsketch.com/api/tracking/games

# NBA player and ball tracking, 2025–26 and 2026–27

This archive contains timestamped court positions, tracking-derived plays and NBA play-by-play. Player and ball coordinates first appear on **January 19, 2026** (Oklahoma City at Cleveland). The 2026–27 coordinates and CourtSketch action tables start on **October 20, 2026**.

| Season | Coordinate coverage | Where to start |
| --- | --- | --- |
| 2025–26 | 666 games from January 19 through June 13, 2026. This includes 575 regular-season, 6 play-in and 85 playoff games. Twelve additional Hawks games have tracking-derived statistics and play records. | [Game inventory](data/2025-26/game-inventory.csv) · [Hawks recovery inventory](data/2025-26/hawks-recovery-inventory.csv) |
| 2026–27 | From opening night, October 20, 2026. The nightly report counts games and periods with coordinates, lists gaps and gives the latest covered game date. | **[Latest coverage and gaps](data/2026-27/current-coverage.md)** · [Nightly records by game ID](data/nightly-tracking.json) |

In the 2026–27 nightly report, a period counts as observed when an identified player and the ball have numeric XY at the same timestamp inside the period. Even a game with all quarters covered can have gaps within possessions. Use U.S. game dates for schedules and preserve the leading zeros in NBA game IDs.

## The 12 recovered Hawks games

For 12 Atlanta games from January 19 through February 11, Johnson’s inventory recorded a decoding error and the distributed archive lacks a trajectory file. CourtSketch’s historical **Tracking PBP** product supplies measurements for those games. The public replay viewer does not serve their player-and-ball frames. The recovery adds three layers, all keyed by NBA game ID. [Recovery inventory](data/2025-26/hawks-recovery-inventory.csv) · [CourtSketch Tracking PBP](https://www.courtsketch.com/tracking-pbp)

| Files | Contents |
| --- | --- |
| [Game and player statistics](data/2025-26/courtsketch-tracking-pbp/games) | Game-level offense and defense for both teams and 246 player appearances across the 12 games. Each game includes the provider’s coverage flags, NBA final score and any differences between a team’s offense and its opponent’s defensive totals. [Field definitions](data/2025-26/courtsketch-tracking-pbp/definitions.json) |
| [Tracking-derived plays](data/2025-26/courtsketch-tracking-plays/games) | Per-game gzip JSON contains 1,007 drives, 903 potential assists, 2,373 possession records and 1,987 measured shots from the Atlanta offense and defense queries. All 1,987 shots match official NBA attempts. These categories overlap within a possession. [Play coverage](data/2025-26/courtsketch-tracking-plays/coverage.json) |
| [Official NBA play-by-play](data/2025-26/play-by-play) | 6,101 NBA events across the 12 games. A separate CSV contains all 2,222 field-goal attempts and their NBA shot-chart XY. The source reports `(0,0)` for 61 attempts. [Shot-location CSV](data/2025-26/shot-location-fallback/public-pbp-shot-locations.csv) |

For **Milwaukee at Atlanta on January 19** (`0022500014`), CourtSketch reports 307 Atlanta passes, 55 drives and 53 potential assists. A potential-assist row identifies a pass leading to a shot. The 307 total does not imply 307 timestamped release-and-catch rows. For this regular season CourtSketch inferred touches from positions. [Game statistics](data/2025-26/courtsketch-tracking-pbp/games/0022500014.json) · [Tracking-derived plays](data/2025-26/courtsketch-tracking-plays/games/0022500014.json.gz)

When joining the shot-location CSV to NBA play-by-play, select `isFieldGoal == 1` before matching game ID and `actionNumber`. In these 12 games, 128 shot attempts share their action number with another event. Filtering to field goals matches all 2,222 shots on shooter, period, clock and XY.

To read the passes that led to Atlanta shots in the Milwaukee game, run this Python from the repository root. `clock` is seconds remaining in the period and player IDs are NBA person IDs.

```python
import gzip
import json

path = "data/2025-26/courtsketch-tracking-plays/games/0022500014.json.gz"
with gzip.open(path, "rt", encoding="utf-8") as stream:
    plays = json.load(stream)["records"]["potential_assists"]
for play in plays:
    if play["offense"] == "ATL":
        print(play["period"], play["clock"], play["passer"], play["receiver"])
```

## Read a game

A normal Git clone includes the compressed game files. Allow about 15 GB for the checkout and Git’s copy. The scripts use Python 3.11 or later and its standard library.

```sh
git clone https://github.com/arthurhu5498/nba-tracking-2025-26-and-2026-27.git
cd nba-tracking-2025-26-and-2026-27
python scripts/read_frames.py --source neil --game 0022500015 --count 3
python scripts/read_frames.py --source hoopology --game 0022600001 --count 3
python scripts/read_frames.py --source courtsketch --game 0022600203 --count 3
```

Each output line gives a Unix timestamp in milliseconds and the ball and identified players observed at that instant, with coordinates in **feet**. The reader merges each provider’s full-game file and supplemental quarters. On Windows, `py -3` can be used in place of `python`.

## Coordinates, actions and sources

| Source | Files and interpretation |
| --- | --- |
| **NBA Game Pulse, 2025–26** | Neil Johnson’s `games/YYYY-MM-DD/GAME_ID/tracking.jsonl.gz` stores normalized XYZ in feet, timestamps, lineups, game and shot clocks, and quality flags. The raw position histories use inches. The archive contains 19,440,900 normalized timestamp records. Its coverage reports flag 43 games with quarter-level issues. [Publisher files](data/2025-26/NBA-2025-26-Available-Tracking) · [Verification](data/2025-26/verification.json) · [Johnson’s methodology](https://www.neilball.org/p/nba-released-player-tracking-data-for-2025-26-season) |
| **Hoopology, 2026–27** | Each `GAME_ID.windows.jsonl.gz` contains 30-second requests, their HTTP status and the returned frames. A frame’s `t` is Unix milliseconds and `f` maps entity IDs to XYZ in inches. Empty windows and missing entities are preserved. [Game files](data/2026-27/hoopology) · [Hoopology replay](https://hoopologyviz.com/replay) |
| **CourtSketch replays, 2026–27** | Game ZIPs contain an index, stats, coverage and frame windows. Within a window, align `t[i]`, `ball[i]` and `players[PLAYER_ID][i]`. Coordinates are in inches. Some games also have loose clip windows or a supplemental quarter. [Game ZIPs](data/2026-27/games) · [CourtSketch viewer and definitions](https://www.courtsketch.com/tracking) |
| **CourtSketch action tables, 2026–27** | A separate ZIP contains indexed plays for 269 games through November 25, including passes with release/catch times and player IDs, drives, screens and detected coverages. It contains 266 populated stats files with 46,789 shot rows. For a first look, open `games/0022600001/index.json` and inspect `actions.passes`. CourtSketch assigns the action labels and marks several categories experimental. [Index and statistics ZIP](data/2026-27/game-indexes-and-tracking-stats.zip) · [Contents and counts](data/2026-27/game-indexes-and-tracking-stats.verification.json) |

In the position feeds, the origin is midcourt, X runs along the court and Y runs across it. Ball Z measures observed height. The NBA play-by-play fields `xLegacy` and `yLegacy` use a separate shot-chart coordinate system. For timing or speed, use actual timestamps. The 59-game Hoopology timing sample found a median interval of roughly 200 milliseconds.

Both replay sites credit NBA tracking. Johnson’s historical receipts identify the NBA App’s Game Pulse delivery host as `nba-cdn.cloud.easelive.tv`. The current replay sites’ exact upstream collection routes remain unconfirmed. Overlapping game files can contain the same positions at different precision. Match timestamp and entity ID before combining feeds. [Historical receipt](data/2025-26/NBA-2025-26-Available-Tracking/games/2026-01-19/0022500015/raw/index.json) · [Cross-source checks](diagnostics/2026-27/cross-source)

## Nightly coverage and downloads

The nightly job is scheduled for **4:17 a.m. America/Chicago**. It checks recent schedule dates through yesterday, catches up missed dates and retries unresolved quarters and overtimes. Hoopology is checked first, followed by CourtSketch for missing periods. Successful files are kept when another game encounters an upstream error. The job records pending games, observed periods and provider cooldowns. [Workflow](.github/workflows/nightly-tracking.yml) · [Current coverage](data/2026-27/current-coverage.md)

The November 27 release covered 280 of 281 finished games. By December 4, the archive held coordinates for 326 of 327 finished games, with observations in every played period in 322 games and partial coverage in four. CourtSketch supplied two November 9 games missing from Hoopology and the fourth quarter of Spurs at Mavericks on December 4. Denver–Indiana in Mexico City on November 7 has 470 official events and shot locations for all 188 field-goal attempts. [Original snapshot](data/2026-27/snapshot.json) · [Fourth-quarter supplement](data/2026-27/courtsketch-periods/0022601203) · [Mexico City play-by-play](data/2026-27/play-by-play/0022600189.json)

```sh
python scripts/download_hoopology.py --date 2026-12-04 --list
python scripts/download_hoopology.py --game-id 0022600064
python scripts/download_courtsketch.py --game 0022600203
python scripts/download_play_by_play.py 0022500014
```

The replay collectors preserve existing game files and checkpoint incomplete work in `data/.download-cache/`. Keep this directory to resume after a rate limit or interrupted download. Use each collector’s `--help` for date ranges and alternate output directories.

## Verification and examples

```sh
python scripts/verify.py
python scripts/verify.py --prefix data/2025-26
python scripts/download_2025_26.py --verify-only
python scripts/download_hawks_tracking_plays.py --verify-only
```

The first two commands check the files listed in the repository’s SHA-256 manifest, including the historical Hawks recovery. Evolving nightly files are tracked separately in Git. The other checks verify Johnson’s original publisher files and reconstruct each archived CourtSketch play response to check its digest. To rebuild the Hawks data into another directory, see the [stats collector](scripts/download_hawks_tracking_pbp.py) and [play collector](scripts/download_hawks_tracking_plays.py) for input and cache options. [Repository manifest](MANIFEST.sha256) · [Publisher verification](data/2025-26/verification.json)

The examples include a Luka Dončić transition and closeout study, a Paolo Banchero drive-and-kick analysis and a Toumani Camara tracking clip. The diagnostics document missing stretches, shot-release coverage and joins between sources. [Examples](examples/README.md) · [Diagnostics](diagnostics)

# NBA player and ball tracking, 2025–26 and 2026–27

This release contains timestamped court coordinates for **946 distinct NBA games** across two seasons. The 2026–27 snapshot includes completed games through **November 27, 2026**, U.S. game date. The five games scheduled for November 28 were still pending when these files were packaged.

| Season | Coordinate coverage | Where to start |
| --- | --- | --- |
| 2025–26 | 666 games from January 19 through June 13, 2026. The mix is 575 regular-season games, 6 play-in games and 85 playoff games. | `data/2025-26/game-inventory.csv` |
| 2026–27 | 280 of 281 completed regular-season games. Hoopology supplied 278 game archives. CourtSketch supplied 22 game archives, with 20 games in both sources. | `data/2026-27/game-coverage.csv` |

Game coverage means some coordinates were observed. A game can have a missing quarter, a player who disappears during a possession, or a ball that drops out near shot release.

## Open your first game

A normal clone downloads the data, scripts and documentation together. You need access to this private repository and enough disk space for both the working files and Git's local copy. Allow about 15 GB for a fresh clone. No Git LFS setup is required.

```sh
git clone https://github.com/arthurhu5498/nba-tracking-2025-26-and-2026-27.git
cd nba-tracking-2025-26-and-2026-27
```

The 2025–26 publisher files are under `data/2025-26/NBA-2025-26-Available-Tracking/`, organized by game. The original per-game gzip files retain their published bytes. The scripts run on Python 3.11 or newer with the standard library. On Windows, `py -3` can be used in place of `python`.

```sh
python scripts/read_frames.py --source hoopology --game 0022600001 --count 3
python scripts/read_frames.py --source courtsketch --game 0022600203 --count 3
python scripts/read_frames.py --source neil --game 0022500015 --count 3
```

Each line printed is a timestamp, a ball position and the positions of identified players seen at that moment. This reader converts all three feeds to **feet** and selects frames containing the ball and at least one player. The source files preserve additional fields, missing observations and original precision. Keep game IDs as text so their leading zeros survive.

## Download more games

### Nightly updates

The [nightly GitHub Actions job](https://github.com/arthurhu5498/nba-tracking-2025-26-and-2026-27/actions/workflows/nightly-tracking.yml) runs at **4:17 a.m. America/Chicago** on the default branch. Open the workflow and select **Run workflow** for a manual run. Successful downloads are committed directly to this repository.

Each run checks the three most recent NBA schedule dates through yesterday, catches up on missed dates, and revisits the [pending game list](data/nightly-tracking.json). Once the NBA marks a game final, the job tries Hoopology first. A quarter or overtime period counts as observed when at least one timestamp inside that period has numeric XY for both the ball and an identified player. A covered quarter can still contain gaps.

CourtSketch is checked only for periods still missing after Hoopology. Each source keeps its own files. Additional Hoopology periods live in `data/<season>/hoopology-periods/<game>/` and CourtSketch periods in `data/<season>/courtsketch-periods/<game>/`. Use the corresponding source in `scripts/read_frames.py` to read its full-game file and supplements chronologically. Prefer Hoopology for periods observed in both sources when combining the two.

The queue retains unresolved periods until they are covered, including games older than three days. If a provider imposes a cooldown, the job keeps completed quarters, saves unfinished downloads when possible, and retries later. An upstream error can mark a run as failed even when other games were successfully committed. The [starting inventory](data/2026-27/nightly-baseline.json) records quarter coverage for the 281 games through November 27, 2026. The nightly state records subsequent completions and remaining gaps.

### Manual downloads

For future games, start with a Hoopology date. The first command below checks the NBA schedule and prints the status. The second collects finished games with a published replay. Replace the dates for a different slate or range. Rerun after the final buzzer if a game is pending.

```sh
python scripts/download_hoopology.py --date 2026-11-28 --list
python scripts/download_hoopology.py --date 2026-11-28
python scripts/download_hoopology.py --from-date 2026-11-29 --to-date 2026-12-01
```

For one known game ID, use the corresponding command below. The Lakers–Hawks example is a case where CourtSketch carried a replay that Hoopology lacked. CourtSketch also accepts a date range from its own catalog.

```sh
python scripts/download_hoopology.py --game-id 0022600064
python scripts/download_courtsketch.py --game 0022600203
python scripts/download_courtsketch.py --start 2026-11-28 --end 2026-11-29 --list
```

Both collectors preserve existing game files and checkpoint unfinished downloads in `data/.download-cache/`. Keep that directory when resuming. They pace requests and back off on rate-limit responses. CourtSketch can impose an hourly clip quota. An availability flag may appear before a replay contains coordinates. Use the download result to determine whether a game was actually saved. New Hoopology game receipts are written under `data/<season>/hoopology/updates/`; new CourtSketch ZIPs contain their own `coverage.json`. The release inventories and manifest describe this snapshot.

To check or restore the prior season, use the historical downloader. It verifies the publisher files in the repository layout. For games missing camera data, the NBA play-by-play script saves official event records when available.

```sh
python scripts/download_2025_26.py
python scripts/download_2025_26.py --verify-only
python scripts/download_play_by_play.py 0022600189
```

Use `--help` on each script for its options. The default destination is the repository's `data/` folder. Pass `--data-dir PATH` to collect in a separate location. These scripts use the public source pages and downloads listed below. The website interfaces and their availability can change.

## Where the data came from

- **2025–26.** Neil Johnson published the NBA Game Pulse histories he recovered, plus game metadata, normalized positions and coverage reports. The archive contains **19,440,900 normalized timestamp records**. Its manifest flags 43 archived games for quarter coverage issues. There is a separate inventory of missing games from January 19 onward and a shot-location fallback for 12 Hawks games whose coordinate histories could not be recovered. [Johnson's release and methodology](https://www.neilball.org/p/nba-released-player-tracking-data-for-2025-26-season)
- **2026–27.** The coordinates were collected from the public Hoopology and CourtSketch replay viewers. Both credit NBA tracking. An overlapping observation is often the same player in the same position at the same timestamp, with different rounding. Count the game once, choose a source for a given interval, and match timestamp plus entity ID when comparing the two. Their exact upstream feed has not been independently established. [Hoopology replay](https://hoopologyviz.com/replay) · [CourtSketch tracking viewer](https://www.courtsketch.com/tracking)
- **The three Hoopology gaps.** CourtSketch supplied Lakers–Hawks (`0022600203`) and Cavaliers–Hornets (`0022600204`), both on November 9. The one remaining coordinate gap is Nuggets–Pacers in Mexico City on November 7 (`0022600189`). All 315 consecutive Hoopology windows checked for that game returned no tracking. The saved NBA fallback contains **470 play-by-play events and shot locations for all 188 field-goal attempts**. [NBA play-by-play](https://www.nba.com/game/0022600189/play-by-play)

## Formats and units

| Feed | Storage | Position and time conventions |
| --- | --- | --- |
| Johnson's normalized Game Pulse | Under `data/2025-26/NBA-2025-26-Available-Tracking/`, open `games/YYYY-MM-DD/GAME_ID/tracking.jsonl.gz`. One record is one timestamp. | XYZ in **feet**, origin at midcourt, absolute `timestamp_ms`. Includes `home_players`, `away_players`, `other_players`, `ball`, lineup information and quality fields. The separate raw histories use **inches**. |
| Hoopology | `data/2026-27/hoopology/GAME_ID.windows.jsonl.gz`. Each line is one 30-second request with inclusive bounds, HTTP status and the actual response. | For each frame, `t` is Unix milliseconds and `f` maps player IDs and `ball` to XYZ in **inches** relative to midcourt. Valid responses can contain empty frames or off-court players. A 404 window records a stretch with no published tracking. |
| CourtSketch | `data/2026-27/games/GAME_ID.zip` contains `index.json`, `stats.json`, `coverage.json` and `frames/*.json`. Two additional partially collected games have loose windows in `courtsketch-partial/`. | For a single index `i`, align `t[i]`, `ball[i]` and `players[PLAYER_ID][i]`. Unix milliseconds, **inches** from midcourt, nullable observations. Preserve any extra source fields after XYZ. |
| NBA play-by-play | `data/2026-27/play-by-play/` and the prior season's Hawks shot-location fallback. | Event numbers, periods and game-clock times anchor recorded actions. A shot's `xLegacy` and `yLegacy` describe its shot-chart location in a separate coordinate system. |

In the tracking formats, X runs along the length of the court and Y across its width. The ball's Z value gives its observed height. A player's tracked Z value alone cannot establish a dunker's hand height or vertical leap. To orient shots consistently, determine the basket each team is attacking in that period.

## Using this for analysis

The 278 Hoopology files contain **7,836,129 frames**. In **6,946,907**, the ball and at least one identified player have numeric XY at the same time. Analyses that require all five defenders, the exact on-court lineup, or an uninterrupted pass will have smaller denominators. The timing audit on the first 59 archived games found a median gap of about 200 milliseconds between successive samples. Use each frame's timestamp when measuring motion. A long wall-clock gap may be a timeout or halftime, or it may be missing live play. Check the play-by-play before counting it.

Distances and event labels answer different questions. Two defenders within six feet of a driver is measurable. Whether either defender was assigned to help requires additional evidence. For a closeout, distinguish who was closest at the catch from who was closest at release. For an extra-pass three, retain misses and state the time window used to associate the two passes with the shot. In a pregame prediction test, timestamp features and projected minutes to what was known before tipoff.

The `examples/` directory includes the Luka transition and closeout study, the Paolo drive-and-kick analysis, and a sample tracking clip. `diagnostics/` holds per-game and sample-level coverage checks. The 59-game checks are labeled as samples. The current-season game files, the frozen CourtSketch metadata archive and the examples overlap.

## Verify the release

Run the first command after cloning to verify every file in the repository snapshot. The second checks just the named season. Verification streams each file and compares its SHA-256 to `MANIFEST.sha256`. Extra games downloaded later can coexist with this snapshot.

```sh
python scripts/verify.py
python scripts/verify.py --prefix data/2026-27
```

The 2025–26 verification report records the size and checksum of Johnson's original combined download for provenance. The repository manifest covers its individual files. Source credits and any terms supplied by the original publishers remain associated with their files.

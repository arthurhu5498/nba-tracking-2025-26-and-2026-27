# NBA Game Pulse tracking archive

Read manifest.json for every game's result and aggregate coverage. Game folders are games/YYYY-MM-DD/GAME_ID/. tracking.jsonl.gz contains normalized player and ball XYZ in feet, source timestamps, clocks, lineups, and quality flags. raw/ contains original positions, companion, and statistics JSONL histories in inches. Game IDs preserve leading zeros. Origin is midcourt; x is court length, y court width, z vertical.

Missing coordinates, empty frames, and gaps remain explicit. No coordinate interpolation is added. Clock context uses the latest source Time event; if updates stop, rows can carry an earlier period or clamped clock. Review coverage.json and source event IDs for games with quarter warnings. These are the retained public histories, not guaranteed continuous full-game tracking.

The catalog.sqlite3 games table provides a queryable index. Re-running the same command resumes verified archives; --refresh re-fetches histories. If split ZIPs were requested, extract all parts into the same destination folder.

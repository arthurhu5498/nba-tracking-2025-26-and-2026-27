"""Write the current season's coverage from the committed period inventories."""
import argparse
from pathlib import Path

from nightly_tracking import BASELINE, read, season_for


def render(season, baseline, nightly):
    # A nightly record supersedes its snapshot row after a backfill.
    games = baseline["games"] | nightly["completed"] | nightly["pending"]
    totals = {name: [0, 0] for name in ("Hoopology", "CourtSketch", "Either source")}
    finals = played_periods = awaiting_final = 0
    tracked_dates = []
    gaps = []
    for gid, record in sorted(games.items(), key=lambda item: (item[1]["date"], item[0])):
        if season_for(gid) != season:
            continue
        if not record.get("final", True):  # All games in the baseline were final.
            awaiting_final += 1
            continue
        finals += 1
        played = set(range(1, record["periods"] + 1))
        played_periods += len(played)
        hoop = played.intersection(record["hoopology"])
        court = played.intersection(record["courtsketch"])
        observed = hoop | court
        for source, periods in (("Hoopology", hoop), ("CourtSketch", court), ("Either source", observed)):
            totals[source][0] += bool(periods)
            totals[source][1] += len(periods)
        if observed:
            tracked_dates.append(record["date"])
        if absent := sorted(played - observed):
            gaps.append((record["date"], gid, absent))

    covered, periods = totals["Either source"]
    complete = finals - len(gaps)
    lines = [
        f"# {season} coordinate coverage",
        "",
        f"The nightly collector has scanned the NBA schedule through **{nightly['scanned_through']}**.",
        f"Of **{finals:,}** confirmed final games, **{covered:,}** have player-and-ball coordinates. "
        f"Every played period has observations in **{complete:,}** games. "
        f"Coverage is partial for **{covered - complete:,}** and absent for **{finals - covered:,}**.",
    ]
    if tracked_dates:
        lines.append(f"The first and latest covered U.S. game dates are {tracked_dates[0]} and {tracked_dates[-1]}.")
    if awaiting_final:
        lines.append(f"The collector is awaiting final status for {awaiting_final:,} additional games.")
    lines += [
        "",
        "| Source | Games with coordinates | Played periods with coordinates |",
        "| --- | ---: | ---: |",
        *(f"| {name} | {game_count:,} | {period_count:,} |" for name, (game_count, period_count) in totals.items()),
        "",
        f"Across {played_periods:,} played periods including overtime, {played_periods - periods:,} have no "
        "observed timestamp with numeric XY for both the ball and an identified player. "
        "A single such timestamp qualifies a period. Source counts include separately archived "
        "replay windows and period supplements. Games and periods covered by both sources count once in the combined total.",
    ]
    if gaps:
        lines += ["", "## Missing periods", "", "| Game date | NBA game ID | Missing periods |", "| --- | --- | --- |"]
        for day, gid, absent in gaps:
            labels = ", ".join(f"Q{p}" if p <= 4 else f"OT{p - 4}" for p in absent)
            lines.append(f"| {day} | `{gid}` | {labels} |")
    lines += ["", "Source records are in the [starting inventory](nightly-baseline.json) and "
              "[nightly tracking state](../nightly-tracking.json)."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    data = cli.parse_args().data_dir
    baseline_path = data / BASELINE
    summary = render(baseline_path.parent.name, read(baseline_path), read(data / "nightly-tracking.json"))
    baseline_path.with_name("current-coverage.md").write_text(summary, encoding="utf-8", newline="\n")

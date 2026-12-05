# 2026-27 coordinate coverage

The nightly collector has scanned the NBA schedule through **2026-12-04**.
Of **327** confirmed final games, **326** have player-and-ball coordinates. Every played period has observations in **322** games. Coverage is partial for **4** and absent for **1**.
The first and latest covered U.S. game dates are 2026-10-20 and 2026-12-04.

| Source | Games with coordinates | Played periods with coordinates |
| --- | ---: | ---: |
| Hoopology | 324 | 1,302 |
| CourtSketch | 25 | 92 |
| Either source | 326 | 1,311 |

Across 1,323 played periods including overtime, 12 have no observed timestamp with numeric XY for both the ball and an identified player. A single such timestamp qualifies a period. Source counts include separately archived replay windows and period supplements. Games and periods covered by both sources count once in the combined total.

## Missing periods

| Game date | NBA game ID | Missing periods |
| --- | --- | --- |
| 2026-10-21 | `0022600086` | Q4 |
| 2026-10-22 | `0022600006` | Q3, Q4 |
| 2026-10-24 | `0022600111` | Q3, Q4 |
| 2026-11-07 | `0022600189` | Q1, Q2, Q3, Q4 |
| 2026-11-13 | `0022600036` | Q2, Q3, Q4 |

Source records are in the [starting inventory](nightly-baseline.json) and [nightly tracking state](../nightly-tracking.json).

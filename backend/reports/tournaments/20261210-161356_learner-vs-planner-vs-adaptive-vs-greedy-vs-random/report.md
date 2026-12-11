# Tournament report

- agents: learner, planner, adaptive, greedy, random
- games: 100, 5 players per game, seats rotated every game (fair share = 20%)
- rules version 1.1.0, board radius 5, 40 rounds, dropout events off
- seeds 0 to 99, 8 worker process(es), 168.6 s
- generated: 2026-12-10 16:13:56

## Results

| agent | win rate | 95% CI | score | margin | cells | efficiency | p50 ms | p95 ms | failures |
|---|---|---|---|---|---|---|---|---|---|
| learner | 25.0% | [17.5%, 34.3%] | 347.6 ± 11.6 | -35.8 ± 13.9 | 11.5 | 1.48 | 0.43 | 1.0 | 0 |
| planner | 43.0% | [33.7%, 52.8%] | 356.6 ± 11.1 | -17.9 ± 14.5 | 15.6 | 1.78 | 325.0 | 513.9 | 0 |
| adaptive | 15.0% | [9.3%, 23.3%] | 323.2 ± 13.0 | -65.4 ± 15.5 | 12.6 | 1.72 | 0.60 | 1.5 | 0 |
| greedy | 17.0% | [10.9%, 25.5%] | 326.0 ± 11.2 | -63.8 ± 15.1 | 14.7 | 1.95 | 0.39 | 1.4 | 0 |
| random | 0.0% | [0.0%, 3.7%] | 65.2 ± 4.1 | -328.8 ± 10.5 | 3.1 | 1.62 | 0.00 | 0.00 | 0 |

## Head to head

Share of shared games in which the row agent finished ahead of the column agent.

| | learner | planner | adaptive | greedy | random |
|---|---|---|---|---|---|
| **learner** | - | 0.40 | 0.65 | 0.61 | 1.00 |
| **planner** | 0.60 | - | 0.70 | 0.65 | 1.00 |
| **adaptive** | 0.35 | 0.30 | - | 0.40 | 1.00 |
| **greedy** | 0.39 | 0.35 | 0.60 | - | 1.00 |
| **random** | 0.00 | 0.00 | 0.00 | 0.00 | - |

## How it is measured

- **Win rate**: share of games won; a tie for first gives each tied seat an equal share. The 95% interval is a Wilson score interval.
- **Score**: final score (20 per hex + 1 per coin). **Margin**: own score minus the best rival's score (positive = won by that much).
- **Cells**: hexes held at the end. **Efficiency**: final score / (starting + gathered coins).
- **p50 / p95 ms**: median and 95th percentile time per decision. **Failures**: crashes, illegal moves and decisions over 1.5 x the time budget, each played as a Pass.
- Intervals for means use the normal approximation (mean ± 1.96 standard errors).

## Charts

### Win rate with 95% confidence interval

![Win rate with 95% confidence interval](charts/win_rate.png)

### Score margin over the best rival

![Score margin over the best rival](charts/score_margin.png)

### Hexes held at the end

![Hexes held at the end](charts/territory.png)

### Time per decision

![Time per decision](charts/decision_time.png)

### Win rate by seat

![Win rate by seat](charts/seat_fairness.png)

### Win rate as games accumulate

![Win rate as games accumulate](charts/win_rate_over_games.png)

### Head to head

![Head to head](charts/head_to_head.png)


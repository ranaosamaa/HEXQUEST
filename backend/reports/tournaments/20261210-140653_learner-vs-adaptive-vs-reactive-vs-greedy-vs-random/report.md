# Tournament report

- agents: learner, adaptive, reactive, greedy, random
- games: 100, 5 players per game, seats rotated every game (fair share = 20%)
- rules version 1.1.0, board radius 5, 40 rounds, dropout events off
- seeds 0 to 99, 8 worker process(es), 1.0 s
- generated: 2026-12-10 14:06:53

## Results

| agent | win rate | 95% CI | score | margin | cells | efficiency | p50 ms | p95 ms | failures |
|---|---|---|---|---|---|---|---|---|---|
| learner | 42.0% | [32.8%, 51.8%] | 357.2 ± 10.7 | -18.2 ± 12.6 | 11.9 | 1.52 | 0.32 | 0.76 | 0 |
| adaptive | 22.0% | [15.0%, 31.1%] | 336.7 ± 10.9 | -43.9 ± 14.5 | 14.6 | 1.91 | 0.37 | 1.2 | 0 |
| reactive | 17.5% | [11.3%, 26.1%] | 328.8 ± 11.9 | -56.2 ± 15.0 | 16.1 | 2.01 | 0.01 | 0.03 | 0 |
| greedy | 18.5% | [12.1%, 27.2%] | 329.8 ± 12.9 | -54.6 ± 15.2 | 15.0 | 1.98 | 0.29 | 0.99 | 0 |
| random | 0.0% | [0.0%, 3.7%] | 64.7 ± 3.9 | -325.5 ± 9.5 | 3.1 | 1.60 | 0.00 | 0.00 | 0 |

## Head to head

Share of shared games in which the row agent finished ahead of the column agent.

| | learner | adaptive | reactive | greedy | random |
|---|---|---|---|---|---|
| **learner** | - | 0.65 | 0.69 | 0.70 | 1.00 |
| **adaptive** | 0.35 | - | 0.53 | 0.47 | 1.00 |
| **reactive** | 0.32 | 0.47 | - | 0.51 | 1.00 |
| **greedy** | 0.29 | 0.53 | 0.49 | - | 1.00 |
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


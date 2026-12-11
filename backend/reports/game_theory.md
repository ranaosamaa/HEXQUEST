# HexQuest meta-game: agents as strategies

60 paired games per pair (every map from both seats), 2 players, 32 s.

## Win-rate payoff matrix (row agent against column agent)

| | Wanderer | Warlord | Tactician | Oracle | Strategist |
|---|---|---|---|---|---|
| **Wanderer** | 0.50 | 0.00 | 0.00 | 0.00 | 0.00 |
| **Warlord** | 1.00 | 0.50 | 0.48 | 0.23 | 0.28 |
| **Tactician** | 1.00 | 0.52 | 0.50 | 0.27 | 0.32 |
| **Oracle** | 1.00 | 0.77 | 0.73 | 0.50 | 0.57 |
| **Strategist** | 1.00 | 0.72 | 0.68 | 0.43 | 0.50 |

## Mean score margin (row minus column, 95% CI)

| | Wanderer | Warlord | Tactician | Oracle | Strategist |
|---|---|---|---|---|---|
| **Wanderer** | - | -286 ±15 | -288 ±17 | -326 ±15 | -319 ±15 |
| **Warlord** | +286 ±15 | - | -2 ±20 | -34 ±20 | -34 ±19 |
| **Tactician** | +288 ±17 | +2 ±20 | - | -31 ±21 | -29 ±21 |
| **Oracle** | +326 ±15 | +34 ±20 | +31 ±21 | - | +5 ±20 |
| **Strategist** | +319 ±15 | +34 ±19 | +29 ±21 | -5 ±20 | - |

## Solution concepts

* Constant-sum (win rates add up to 1, every outcome Pareto optimal): **True**
* Best response to each agent: Wanderer -> Warlord, Tactician, Oracle, Strategist; Warlord -> Oracle; Tactician -> Oracle; Oracle -> Oracle; Strategist -> Oracle
* Survive iterated elimination of strictly dominated agents: **Oracle**
* Pure Nash equilibria: (Oracle, Oracle)
* Mixed Nash equilibrium (fictitious play): Oracle 100%
* Game value for the row player: between 0.500 and 0.500
* Mean win rate against the field: Oracle 77%, Strategist 71%, Tactician 52%, Warlord 50%, Wanderer 0%

Reading: an agent in the equilibrium mix is one a rational player would pick knowing the others might too; an eliminated agent is never worth choosing. A non-transitive cycle in the best responses (A beats B beats C beats A) would show up as a mixed equilibrium with several agents.

"""Versioned, FROZEN rules configuration (documented in the README, "The rules in numbers"). Every tunable number lives here.

Action types use the SAME integer values as the Unity client's ActionType enum
(Move=0 ... Pass=6), so messages can be mapped one-to-one later.
"""
from dataclasses import dataclass, asdict

RULES_VERSION = "1.1.0"   # frozen: see the README rules table. Bump on ANY change below (models become stale)

MOVE, CLAIM, REINFORCE, ATTACK, GATHER, UPGRADE, PASS = range(7)
DROP = 7  # internal marker used in match logs when a seat is removed; never a legal agent action
ACTION_NAMES = ("Move", "Claim", "Reinforce", "Attack", "Gather", "Upgrade", "Pass", "Drop")


@dataclass(frozen=True)
class RulesConfig:
    version: str = RULES_VERSION
    board_radius: int = 5            # 5 -> 91 cells, 6 -> 127, 7 -> 169 (4 -> 61 still works for tests)
    rounds: int = 40

    # Economy (v1.1: every amount doubled from v1.0 so the numbers feel weightier; balance unchanged)
    start_resources: int = 20
    start_garrison: int = 2
    start_deposit: int = 4

    claim_cost: int = 10
    reinforce_cost: int = 6
    max_garrison: int = 9
    max_gather_level: int = 3
    upgrade_base_cost: int = 16
    upgrade_step_cost: int = 12
    gather_base: int = 2
    gather_per_level: int = 2

    deposit_density: float = 0.30
    deposit_max: int = 6             # new deposits: 1..deposit_max
    deposit_cap: int = 12            # resource surges never push a deposit above this

    points_per_cell: int = 20
    points_per_resource: int = 1

    # Event probabilities, per round boundary (seeded and hidden from agents).
    p_resource_shift: float = 0.15
    p_blocked_cells: float = 0.10
    p_dropout: float = 0.0           # off by default; enable for dropout experiments
    shift_radius: int = 2
    shift_delta: int = 4
    block_count: int = 3
    block_duration: int = 3

    def upgrade_cost(self, level: int) -> int:
        return self.upgrade_base_cost + self.upgrade_step_cost * level

    def gather_amount(self, level: int, deposit: int) -> int:
        return self.gather_base + self.gather_per_level * level + deposit

    # Scale units: features, rewards and observations divide by these, so changing the economy
    # does not change what the agents' (learned) weights mean.
    @property
    def resource_unit(self) -> float:
        return 3.0 * self.start_resources

    @property
    def score_unit(self) -> float:
        return 10.0 * self.points_per_cell

    @property
    def income_unit(self) -> float:
        return float(self.gather_amount(self.max_gather_level, self.deposit_max)) or 1.0

    def to_dict(self) -> dict:
        return asdict(self)

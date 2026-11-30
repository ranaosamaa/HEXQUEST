import ast
from .base import Agent
from .random_agent import RandomAgent
from .greedy import GreedyAgent
from .planner import PlannerAgent
from .learner import LearnerAgent
from .adaptive import AdaptiveAgent

REGISTRY = {"random": RandomAgent, "greedy": GreedyAgent, "planner": PlannerAgent,
            "adaptive": AdaptiveAgent, "learner": LearnerAgent}

# Shown to clients (lobby / inspector): spec -> short description
CATALOGUE = {
    "random": "Uniform random legal action (sanity baseline).",
    "greedy": "One-step lookahead on a hand-tuned evaluator.",
    "planner": "Flat Monte Carlo lookahead with a shortlist and playout opponent model.",
    "adaptive": "Greedy evaluator re-weighted in-match from observed opponent behaviour and events.",
    "learner": "One-step lookahead with weights learned offline by self-play (frozen at match time).",
}


# The names players see (lobby, seats, feed, captions, inspector). Specs stay the technical names used in
# commands, logs and the database.
DISPLAY_NAMES = {"random": "Wanderer", "greedy": "Warlord", "planner": "Strategist", "adaptive": "Tactician",
                 "learner": "Oracle"}


def display_name(spec: str) -> str:
    base = str(spec or "").partition(":")[0].strip().lower()
    return DISPLAY_NAMES.get(base, base.title() or "Agent")


def make_agent(spec: str, seed: int = 0) -> Agent:
    """'planner' or 'planner:rollouts=24,horizon=4' -> configured agent instance."""
    name, _, params = spec.partition(":")
    kwargs = {}
    for part in filter(None, params.split(",")):
        k, v = part.split("=")
        kwargs[k.strip()] = ast.literal_eval(v.strip())
    return REGISTRY[name](seed=seed, **kwargs)

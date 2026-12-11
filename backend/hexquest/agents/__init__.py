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
    "adaptive": "BDI agent: opponent beliefs, desires, a committed intention that re-weights its evaluator.",
    "learner": "One-step lookahead with weights learned offline by self-play (frozen at match time).",
}


# The names players see (lobby, seats, feed, captions, inspector). Specs stay the technical names used in
# commands, logs and the database.
DISPLAY_NAMES = {"random": "Wanderer", "greedy": "Warlord", "planner": "Strategist", "adaptive": "Tactician",
                 "learner": "Oracle"}


# Where each agent sits in the textbook agent taxonomy (Russell & Norvig; Wooldridge's architectures).
# Sent with every DECISION message so the inspector can label it, and used by the documentation.
AGENT_TYPES = {
    "random": {"type": "Simple reflex (random) agent", "architecture": "none - uniform choice",
               "note": "Acts on no percept at all: the baseline every other agent must beat."},
    "greedy": {"type": "Utility-based agent", "architecture": "Deliberative, one-step lookahead",
               "note": "Simulates each legal action once and maximises a utility function of the result."},
    "planner": {"type": "Goal-based agent with a world model", "architecture": "Deliberative planning (Monte Carlo)",
                "note": "Simulates several rounds ahead with an opponent model and plays for the final score."},
    "adaptive": {"type": "Model-based utility agent", "architecture": "BDI (beliefs, desires, intentions)",
                 "note": "Keeps beliefs about every rival, commits to an intention and re-plans when the world changes."},
    "learner": {"type": "Learning agent", "architecture": "Utility-based, learned value function",
                "note": "Critic: final score margin. Learning element: TD(lambda) weight update. "
                        "Performance element: the frozen one-step lookahead. Problem generator: epsilon exploration."},
}

# The four components of a learning agent (Russell & Norvig), as they appear in the Oracle.
LEARNING_AGENT_COMPONENTS = {
    "performance_element": "LearnerAgent.choose: one-step lookahead with the learned weights (frozen at match time)",
    "critic": "learn/trainer.py: the final score margin (scaled) compared with V(s) after each game",
    "learning_element": "learn/trainer.py update_weights: TD(lambda) / Monte Carlo regression of w",
    "problem_generator": "epsilon-greedy exploration (eps 0.20 -> 0.03) and the opponent pool in self-play",
}


def base_spec(spec: str) -> str:
    return str(spec or "").partition(":")[0].strip().lower()


def display_name(spec: str) -> str:
    base = base_spec(spec)
    return DISPLAY_NAMES.get(base, base.title() or "Agent")


def agent_type(spec: str) -> dict:
    return AGENT_TYPES.get(base_spec(spec), {"type": "Agent", "architecture": "", "note": ""})


def seat_agent(spec: str, seed: int = 0, coach: str = "off", client=None) -> Agent:
    """The agent for a lobby seat. With a coach ("llm" or "rules") a thinking agent becomes a StyledAgent that
    starts in that style and changes style during the match (see styled.py); the Wanderer is never coached."""
    from .styled import StyledAgent, is_coachable
    if coach in ("llm", "rules") and is_coachable(spec):
        return StyledAgent(seed=seed, start=spec, coach=coach, client=client)
    return make_agent(spec, seed)


def make_agent(spec: str, seed: int = 0) -> Agent:
    """'planner' or 'planner:rollouts=24,horizon=4' -> configured agent instance."""
    name, _, params = spec.partition(":")
    kwargs = {}
    for part in filter(None, params.split(",")):
        k, v = part.split("=")
        kwargs[k.strip()] = ast.literal_eval(v.strip())
    return REGISTRY[name](seed=seed, **kwargs)

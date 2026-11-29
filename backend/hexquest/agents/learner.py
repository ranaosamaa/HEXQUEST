import time

from .greedy import GreedyAgent
from .model_io import model_id, resolve_model


class LearnerAgent(GreedyAgent):
    """
    One-step lookahead with LEARNED weights: V(s) = w . features(s).

    At match time (epsilon = 0) the weights are frozen and loaded from a versioned file, so results
    are reproducible. During training the trainer sets epsilon > 0 for exploration and updates the
    weights after every game (see hexquest/learn/trainer.py).

    Fallbacks (proposal section 14): if no model file exists it plays with the hand-tuned weights
    (version "untrained"); if the file fails hash verification it does the same and reports
    "fallback-greedy"; if a decision crashes or overruns its deadline, that turn is played by the
    Greedy policy and the trace records "fallback".
    """
    name = "learner"

    def __init__(self, seed=0, path=None, weights=None, epsilon=0.0):
        if weights is not None:
            w, mid = tuple(weights), model_id(weights)
        else:
            w, mid = resolve_model(path)
        super().__init__(seed, weights=w)
        self._model_id = mid
        self.epsilon = float(epsilon)
        self.fallbacks = 0

    @property
    def version(self):                      # shows up in match logs / the Unity Seats panel
        return self._model_id

    @property
    def model_version(self):
        return self._model_id

    def choose(self, obs, seat, legal, deadline):
        if self.epsilon > 0 and self.rng.random() < self.epsilon:
            self.last_trace = {"n_legal": len(legal), "explore": True}
            return self.rng.choice(legal)
        try:
            action = super().choose(obs, seat, legal, deadline)
            if deadline is not None and time.perf_counter() > deadline:
                raise TimeoutError("learned evaluation overran its deadline")
            return action
        except Exception as e:                 # never let the model lose a turn: play Greedy instead
            self.fallbacks += 1
            action = GreedyAgent.choose(GreedyAgent(self.seed), obs, seat, legal, None)
            self.last_trace = {"n_legal": len(legal), "fallback": type(e).__name__, "model": self._model_id}
            return action

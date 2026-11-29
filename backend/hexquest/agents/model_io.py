"""Save / load learned weight files. A model file is plain JSON so it can be versioned in Git.

Every file carries model_id = hash of its weights. load_model() re-computes it and refuses a file whose
weights do not match (corrupt or hand-edited), and resolve_model() then falls back to the hand-tuned
weights (= Greedy) and reports it, as the proposal's failure-handling table requires.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Optional, Sequence, Tuple

from .features import DEFAULT_WEIGHTS, FEATURE_NAMES

MODEL_FORMAT = 1
REPO_MODEL = Path(__file__).resolve().parents[2] / "models" / "learner_best.json"
log = logging.getLogger("hexquest.models")


def model_id(weights: Sequence[float]) -> str:
    return hashlib.sha1(",".join(f"{w:.5f}" for w in weights).encode()).hexdigest()[:8]


def file_hash(path) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


def save_model(path, weights: Sequence[float], meta: Optional[dict] = None) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    doc = {"format": MODEL_FORMAT, "feature_names": list(FEATURE_NAMES),
           "weights": [float(w) for w in weights], "model_id": model_id(weights), "meta": meta or {}}
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)


def load_model(path) -> Tuple[Tuple[float, ...], dict]:
    with open(path) as f:
        doc = json.load(f)
    if doc.get("feature_names") != list(FEATURE_NAMES):
        raise ValueError(f"{path}: feature set differs from this code version; retrain the model")
    weights = tuple(float(w) for w in doc["weights"])
    if len(weights) != len(FEATURE_NAMES):
        raise ValueError(f"{path}: expected {len(FEATURE_NAMES)} weights, found {len(weights)}")
    if doc.get("model_id") and doc["model_id"] != model_id(weights):
        raise ValueError(f"{path}: model_id does not match its weights (file corrupt or edited)")
    return weights, doc.get("meta", {})


def resolve_model(path: Optional[str] = None) -> Tuple[Tuple[float, ...], str]:
    """Find the weights to play with. Order: explicit path, $HEXQUEST_MODEL, ./models, repo models.
    If nothing loads, fall back to the hand-tuned weights (i.e. behave like Greedy):
    id "untrained" when no file exists, "fallback-greedy" when a file exists but failed verification."""
    candidates = [path, os.environ.get("HEXQUEST_MODEL"), "models/learner_best.json", str(REPO_MODEL)]
    failed = False
    for c in candidates:
        if c and Path(c).is_file():
            try:
                w, _ = load_model(c)
                return w, model_id(w)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
                log.warning("model %s rejected: %s", c, e)
                failed = True
    return DEFAULT_WEIGHTS, "fallback-greedy" if failed else "untrained"

"""
"Ask the Rulebook": retrieval-augmented answers to rules questions (the RAG pattern of the agents labs).

    question -> guardrail -> RETRIEVE the most relevant rulebook passages (BM25) -> GENERATE an answer
             grounded only in those passages, with the passages cited -> or say it is not in the rulebook

The corpus is built from the frozen rules configuration at request time, so every number quoted (costs,
points, odds) is the one the engine actually uses. Generation has two modes:

    extractive (default, offline, deterministic)  the answer is the passage sentences that best match the
                                                  question: nothing is invented, so nothing can be wrong
                                                  beyond what the rulebook itself says
    llm (optional)                                with HEXQUEST_LLM_API_KEY (or GROQ_API_KEY) set, an
                                                  OpenAI-compatible chat model (Groq by default, as in the
                                                  labs) rewrites the retrieved passages into a short answer.
                                                  It is told to use ONLY the passages; any error, timeout or
                                                  empty reply falls back to the extractive answer (fail
                                                  closed). No game state or player data is ever sent.

Guardrails: questions are length-limited and stripped of control characters; when the best passage scores
below a threshold the answer is "not in the rulebook" instead of a guess.
"""
import json
import math
import os
import re
import urllib.request
from collections import Counter
from functools import lru_cache
from typing import List, Optional, Tuple

from .rules import RulesConfig

MAX_QUESTION = 200
MIN_SCORE = 1.2               # below this the rulebook is considered silent on the question
LLM_URL = os.environ.get("HEXQUEST_LLM_URL", "https://api.groq.com/openai/v1/chat/completions")
LLM_MODEL = os.environ.get("HEXQUEST_LLM_MODEL", "openai/gpt-oss-20b")


def corpus(cfg: Optional[RulesConfig] = None) -> List[Tuple[str, str]]:
    """(section title, text) passages. Numbers come from the rules configuration."""
    c = cfg or RulesConfig()
    return [
        ("Goal and scoring",
         f"The quest lasts {c.rounds} rounds. After the final round the hero with the highest score wins. "
         f"Every hex you own is worth {c.points_per_cell} points and every coin you keep is worth "
         f"{c.points_per_resource} point. Ties are broken in favour of the hero holding more land; "
         f"heroes still tied share the win."),
        ("Turn order",
         "Each round every hero still in the quest acts exactly once, in seat order. On your turn you perform "
         "one deed: Move, Claim, Reinforce, Attack, Gather, Upgrade or Pass. Deeds you cannot afford or use "
         "right now are greyed out. A turn timer can be set in the lobby."),
        ("Starting position",
         f"Every hero starts with {c.start_resources} coins, one home hex with {c.start_garrison} soldiers and "
         f"the hero standing on it; the home hex has a deposit of {c.start_deposit}. About "
         f"{int(c.deposit_density * 100)} percent of the other hexes hold a deposit worth 1 to {c.deposit_max} coins."),
        ("Move",
         "Move steps your hero to a neighbouring hex that is not blocked and not occupied by another hero. "
         "Moving is free. Your hero does not have to stand on your own land, but Gather only collects where "
         "the hero stands."),
        ("Claim",
         f"Claim costs {c.claim_cost} coins and takes a free (neutral) hex that touches a hex you already own. "
         "Blocked hexes cannot be claimed. A claimed hex starts with one soldier."),
        ("Reinforce",
         f"Reinforce costs {c.reinforce_cost} coins and adds one soldier to a hex you own. A hex holds at most "
         f"{c.max_garrison} soldiers. Soldiers defend the hex and are the dice used when attacking from it."),
        ("Attack",
         "Attack strikes an enemy hex next to one of your hexes that holds two or more soldiers. Attacking is "
         "free. Each soldier on the attacking hex rolls one die and each soldier on the defending hex rolls one "
         "die; the totals are compared. The attacker needs a strictly higher total: ties favour the defender. "
         "If the attack wins, the hex changes owner and all but one of the attacking soldiers march in; if it "
         "fails, the attacking hex loses one soldier (it never drops below one)."),
        ("Battle odds",
         "More soldiers mean more dice. With the advisor turned on the action bar shows the exact chance that an "
         "attack succeeds, computed from the dice of both stacks. Three soldiers against one win far more often "
         "than two against two, which the defender usually holds because ties favour the defender."),
        ("Gather",
         f"Gather collects coins where your hero stands: {c.gather_base} coins, plus {c.gather_per_level} for "
         f"every gathering level, plus the deposit value of that hex. Standing on a rich deposit therefore pays "
         f"much more. Gathering is the main income."),
        ("Upgrade",
         f"Upgrade raises your gathering level by one, up to level {c.max_gather_level}. The first upgrade costs "
         f"{c.upgrade_base_cost} coins and each further level costs {c.upgrade_step_cost} more. Upgrades pay "
         f"back best early in the quest."),
        ("Pass",
         "Pass ends your turn without doing anything. Press Space to pass. A missed turn under the pass policy "
         "is also a pass."),
        ("Events and fate",
         f"Between rounds fate may intervene, hidden from everyone in advance. A resource surge or depletion "
         f"changes deposits by up to {c.shift_delta} coins around a hex (never above {c.deposit_cap}). A rockslide "
         f"blocks {c.block_count} hexes for {c.block_duration} rounds: nobody can move into, claim, reinforce or "
         f"attack them. A hero may also abandon the quest (dropout); their land stays on the board."),
        ("Advisor and assistance",
         "The advisor can be switched on in the lobby. It shows attack odds and suggests a deed for your turn. "
         "Matches played with the advisor are marked as assisted in the chronicles. Agents never receive any "
         "advice."),
        ("Turn timer and disconnects",
         "With a turn timer a human who does not act in time misses the turn. The disconnect policy decides what "
         "happens to an absent player's seat: autopilot lets an AI play it until the player returns, pass simply "
         "passes. After several missed turns in a row the seat is removed from the quest."),
        ("Seats, takeover and handback",
         "Any seat can be taken over by a human or handed back to an AI from the Seats panel; the change takes "
         "effect from the next turn. Friends join an open seat with the match code from the main menu, and "
         "spectators can watch without a seat."),
        ("Opponents",
         "Wanderer plays at random. Warlord takes the best immediate gain. Strategist simulates many futures before choosing. "
         "Tactician watches its rivals, commits to an intention such as defend or expand and adapts during the "
         "match. Oracle plays with judgement learned from thousands of self-play games."),
        ("Chronicles and replays",
         "Every match is saved. The Chronicles screen lists past matches and replays any of them move by move; "
         "the replay recomputes every state from the seed and checks it against the saved hashes. The Hall of "
         "Fame counts wins per champion across every game server."),
        ("Finding a match online",
         "Find Match puts you in a queue; when enough players are waiting the matchmaker creates a match on a "
         "game server and the open seats are filled by AI opponents. If a game server fails, the match continues "
         "on another one from its saved moves and you are reconnected automatically."),
    ]


# ---------------------------------------------------------------------------- retrieval (BM25)

SYNONYMS = {
    "coin": "resource", "coins": "resource", "gold": "resource", "money": "resource", "resources": "resource",
    "soldier": "garrison", "soldiers": "garrison", "troops": "garrison", "army": "garrison", "units": "garrison",
    "hexes": "hex", "cell": "hex", "cells": "hex", "tile": "hex", "tiles": "hex", "land": "hex", "territory": "hex",
    "fight": "attack", "battle": "attack", "combat": "attack", "invade": "attack", "capture": "attack",
    "roll": "dice", "rolls": "dice", "die": "dice", "chance": "odds", "probability": "odds",
    "hero": "hero", "leader": "hero", "walk": "move", "step": "move",
    "win": "win", "winner": "win", "victory": "win", "points": "score", "point": "score",
    "price": "cost", "costs": "cost", "expensive": "cost", "much": "cost",
    "level": "upgrade", "collect": "gather", "income": "gather", "mine": "gather",
    "skip": "pass", "timer": "timer", "time": "timer", "afk": "disconnect", "leave": "disconnect",
    "ai": "opponent", "bot": "opponent", "bots": "opponent", "agent": "opponent", "agents": "opponent",
    "tie": "tie", "ties": "tie", "draw": "tie", "replay": "replay", "replays": "replay", "history": "replay",
}
STOP = set("a an the of to in on at is are be can i my me you your it its do does how what when where why which "
           "who will would should could and or for with if than then this that there from by as any have has get".split())


def tokens(text: str) -> List[str]:
    out = []
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in STOP:
            continue
        w = SYNONYMS.get(w, w)
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = SYNONYMS.get(w[:-1], w[:-1])
        out.append(w)
    return out


class Index:
    def __init__(self, docs: List[Tuple[str, str]], k1: float = 1.4, b: float = 0.75):
        self.docs = docs
        self.toks = [tokens(title + " " + title + " " + text) for title, text in docs]   # titles count double
        self.tf = [Counter(t) for t in self.toks]
        self.avg = sum(len(t) for t in self.toks) / max(1, len(self.toks))
        n = len(docs)
        df = Counter(w for t in self.toks for w in set(t))
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, k: int = 3) -> List[Tuple[float, int]]:
        q = tokens(query)
        scored = []
        for i, tf in enumerate(self.tf):
            dl = len(self.toks[i])
            s = 0.0
            for w in q:
                f = tf.get(w, 0)
                if f:
                    s += self.idf.get(w, 0.0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avg))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        return scored[:k]


@lru_cache(maxsize=4)
def _index(cfg_json: str) -> Index:
    return Index(corpus(RulesConfig(**json.loads(cfg_json))))


# ---------------------------------------------------------------------------- generation

def _sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def extractive_answer(question: str, passages: List[Tuple[str, str]], max_sentences: int = 3) -> str:
    """The passage sentences sharing the most terms with the question, in rulebook order."""
    q = set(tokens(question))
    ranked = []
    for pi, (_, text) in enumerate(passages):
        for si, sent in enumerate(_sentences(text)):
            overlap = len(q & set(tokens(sent)))
            if pi > 0 and overlap < 2:
                continue                              # a second passage only adds clearly relevant sentences
            ranked.append((overlap + (0.5 if pi == 0 else 0.0), -pi, -si, sent))
    ranked.sort(reverse=True)
    best = [r for r in ranked[:max_sentences] if r[0] > 0.5] or ranked[:1]
    best.sort(key=lambda r: (-r[1], -r[2]))          # back to reading order
    return " ".join(r[3] for r in best)


def _llm_key() -> str:
    """The same key as the agents' style coach: the environment or a .env file (see hexquest/llm.py)."""
    from .llm import setting
    if setting("HEXQUEST_LLM", "on").lower() in ("off", "0", "false", "no"):
        return ""
    return setting("HEXQUEST_LLM_API_KEY") or setting("GROQ_API_KEY")


def llm_answer(question: str, passages: List[Tuple[str, str]], timeout: float = 8.0) -> Optional[str]:
    key = _llm_key()
    if not key:
        return None
    context = "\n\n".join(f"[{title}] {text}" for title, text in passages)
    from .llm import reasoning_options
    body = {"model": LLM_MODEL, "temperature": 0, "max_tokens": 400, **reasoning_options(LLM_MODEL), "messages": [
        {"role": "system", "content": "You answer questions about the board game HexQuest. Use ONLY the rulebook "
                                      "passages provided. If they do not contain the answer, reply exactly: "
                                      "NOT_IN_RULEBOOK. Answer in at most three sentences."},
        {"role": "user", "content": f"Rulebook passages:\n{context}\n\nQuestion: {question}"}]}
    req = urllib.request.Request(LLM_URL, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "hexquest-server/1.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = json.loads(resp.read())["choices"][0]["message"]["content"].strip()
    except Exception:
        return None                                   # fail closed: the extractive answer is used
    return text or None


def clean_question(q: str) -> str:
    q = re.sub(r"[\x00-\x1f\x7f]", " ", str(q or ""))
    return re.sub(r"\s+", " ", q).strip()[:MAX_QUESTION]


def ask(question: str, cfg: Optional[RulesConfig] = None, use_llm: bool = True) -> dict:
    q = clean_question(question)
    out = {"question": q, "answer": "", "found": False, "mode": "extractive", "sources": []}
    if len(tokens(q)) == 0:
        out["answer"] = "Ask about a rule, for example: how much does a claim cost? or who wins a tie?"
        return out
    c = cfg or RulesConfig()
    idx = _index(json.dumps(c.to_dict(), sort_keys=True))
    hits = idx.search(q, k=3)
    if not hits or hits[0][0] < MIN_SCORE:
        out["answer"] = "The rulebook does not cover that. Try asking about deeds, costs, battles, scoring or events."
        return out
    keep = [(s, i) for s, i in hits if s >= 0.5 * hits[0][0]][:2]
    passages = [idx.docs[i] for _, i in keep]
    out["sources"] = [{"section": idx.docs[i][0], "score": round(s, 2)} for s, i in keep]
    out["found"] = True
    generated = llm_answer(q, passages) if use_llm else None
    if generated and "NOT_IN_RULEBOOK" not in generated:
        out["answer"], out["mode"] = generated, "llm"
    else:
        out["answer"] = extractive_answer(q, passages)
    return out


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Ask the HexQuest rulebook a question.")
    ap.add_argument("question", nargs="+")
    ap.add_argument("--no-llm", action="store_true")
    a = ap.parse_args()
    r = ask(" ".join(a.question), use_llm=not a.no_llm)
    print(r["answer"])
    for s in r["sources"]:
        print(f"  [{s['section']}  {s['score']}]")


if __name__ == "__main__":
    main()

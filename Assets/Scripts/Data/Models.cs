using System;
using System.Collections.Generic;

namespace HexQuest
{
    // ---------------------------------------------------------------------
    // These classes mirror the server's message contract (backend/hexquest/server/protocol.py).
    // Field names are snake_case on purpose so JsonUtility reads the server's JSON directly.
    // Enums travel as ints. JsonUtility cannot read dictionaries or top-level arrays, so the
    // server only ever sends objects and lists.
    // ---------------------------------------------------------------------

    public enum SeatType { Empty = 0, Human = 1, Agent = 2 }
    public enum ActionType { Move, Claim, Reinforce, Attack, Gather, Upgrade, Pass }
    public enum CellStatus { Normal = 0, Blocked = 1 }
    public enum ConnectionStatus { Connecting, Connected, Reconnecting, Lost, Searching }

    [Serializable]
    public class CellData
    {
        public HexCoord coord;
        public int owner = -1;          // -1 = neutral, otherwise player_id
        public int garrison;
        public int deposit;             // resource deposit on this cell
        public CellStatus status;       // Blocked = impassable (event)
    }

    [Serializable]
    public class PlayerData
    {
        public int player_id;
        public string name;
        public SeatType seat_type;
        public string controller_id;    // user id, or agent + model version
        public string controller_type;  // "human", "agent" or "autopilot" (human seat played by the autopilot)
        public string agent_spec;
        public string model_version;
        public bool connected = true;
        public int missed_turns;
        public HexCoord leader;
        public int resources;
        public int gather_level;
        public bool active = true;
        public int score;
    }

    [Serializable]
    public class LegalAction
    {
        public ActionType action_type;
        public HexCoord source;         // e.g. attacking cell, or leader cell
        public HexCoord target;         // hex the action is applied to
        public int cost;
        public float odds;              // attack win chance, only when the lobby enabled assistance
    }

    /// <summary>STATE / SNAPSHOT message: full authoritative snapshot + what THIS client may do.</summary>
    [Serializable]
    public class StateMessage
    {
        public string type = "STATE";
        public string performative;     // FIPA-ACL speech act: "inform"
        public int protocol_version = 2;
        public string match_id;
        public int turn_id;
        public int round;
        public int max_rounds;
        public int active_player = -1;
        public int state_revision;
        public bool game_over;
        public List<CellData> cells = new List<CellData>();
        public List<PlayerData> players = new List<PlayerData>();
        public List<LegalAction> legal_actions = new List<LegalAction>();
        public List<int> your_seats = new List<int>();   // seats this connection controls
        public float deadline_seconds;                    // time left for the current human turn (0 = no limit)
        public float turn_seconds;
        public int event_seq;
        public bool assistance;
        public bool has_suggestion;
        public LegalAction suggestion;                    // advisor's pick (assistance only)
        public RulesInfo rules = new RulesInfo();         // numbers for tooltips; the server decides legality
        public int version;                // versioned update: number of actions applied so far
        public bool waiting_for_players;   // matchmade game: waiting for the matched players to connect
    }

    /// <summary>Rule numbers the server sends with every STATE, so the client never hard-codes them.</summary>
    [Serializable]
    public class RulesInfo
    {
        public string version = "1.1.0";
        public int claim_cost = 10;
        public int reinforce_cost = 6;
        public int upgrade_base_cost = 16;
        public int upgrade_step_cost = 12;
        public int max_gather_level = 3;
        public int max_garrison = 9;
        public int gather_base = 2;
        public int gather_per_level = 2;
        public int points_per_cell = 20;
        public int points_per_resource = 1;
        public int UpgradeCost(int level) { return upgrade_base_cost + upgrade_step_cost * level; }
    }

    /// <summary>ACTION message: client -> server.</summary>
    [Serializable]
    public class ActionRequest
    {
        public string type = "ACTION";
        public string performative = "request";   // FIPA-ACL speech act
        public string match_id;
        public int turn_id;
        public int player_id;
        public ActionType action_type;
        public HexCoord source;
        public HexCoord target;
        public string request_id;
        public int expected_state_revision;
    }

    /// <summary>RESULT message: server -> everyone. 'summary' is display text for the event feed.</summary>
    [Serializable]
    public class ResultMessage
    {
        public int actor;
        public ActionType action_type;
        public bool accepted;
        public string error;
        public string summary;
        public HexCoord target;     // cell the action touched
        public HexCoord source;     // attack: the attacking cell
        public int amount;          // e.g. resources gathered
        public int roll_a;          // attack: attacker's dice total
        public int roll_b;          // attack: defender's dice total
        public List<int> dice_a = new List<int>();   // attack: each attacker die (server-rolled)
        public List<int> dice_b = new List<int>();   // attack: each defender die
        public int defender = -1;   // attack: seat that owned the target
        public bool won;            // attack: did the attacker capture the cell?
        public string actor_type;   // human / agent / autopilot / system
        public int seq;
        public string request_id;
        public string performative; // FIPA-ACL: "agree" (accepted) or "refuse" (rejected)
    }

    [Serializable]
    public class EventMessage
    {
        public int event_id;
        public string kind;         // resource_shift / blocked_cells / dropout
        public int round;
        public List<HexCoord> cells = new List<HexCoord>();
        public int duration;
        public int delta;
        public int seat = -1;
        public string summary;
    }

    [Serializable]
    public class SeatUpdateMessage
    {
        public string match_id;
        public int seat;
        public string previous;
        public string @new;
        public string controller_id;
        public string agent_spec;
        public string model_version;
        public int effective_turn;
        public string reason;       // join, takeover, handback, resume, disconnect, reconnect, timeout_autopilot, dropout
        public bool accepted;
        public string error;
        public string request_id;
    }

    [Serializable]
    public class JoinedMessage
    {
        public string match_id;
        public string token;
        public List<int> seats = new List<int>();
        public bool host;
        public bool spectator;
        public int event_seq;
        public int player_count;
    }

    [Serializable]
    public class DecisionCandidate
    {
        public ActionType action_type;
        public HexCoord source;
        public HexCoord target;
        public float value;
        public string label;
    }

    [Serializable]
    public class KeyValue
    {
        public string key;
        public string value;
    }

    /// <summary>An agent's decision trace, for the agent inspector.</summary>
    [Serializable]
    public class DecisionMessage
    {
        public int seat;
        public int seq;
        public int turn_id;
        public int round;
        public string controller_id;
        public string actor_type;
        public string model_version;
        public float latency_ms;
        public string summary;
        public List<DecisionCandidate> candidates = new List<DecisionCandidate>();
        public List<KeyValue> details = new List<KeyValue>();
        public string agent_type;     // e.g. "Learning agent" (agent taxonomy)
        public string architecture;   // e.g. "BDI (beliefs, desires, intentions)"
        public string agent_note;     // one line: how that type shows in this agent
    }

    [Serializable]
    public class SeatRequest
    {
        public string type = "SEAT_REQUEST";
        public string match_id;
        public int seat;
        public string change;       // takeover / handback / spectate
        public string request_id;
    }

    [Serializable]
    public class MatchConfig
    {
        public int player_count = 3;    // 2..6
        public int board_radius = 5;    // 5 -> 91 cells, 6 -> 127, 7 -> 169
        public int rounds = 40;
        public int map_seed = 12345;

        // Controller for seat 2, 3, ... (seat 1 is you). "human" = an open seat another player can join.
        // Agent examples: "planner", "greedy", "random", "adaptive", "learner", "planner:rollouts=50,horizon=4"
        public List<string> agents = new List<string> { "planner", "greedy", "random", "greedy", "random" };

        public float human_turn_seconds = 60f;       // 0 = no time limit
        public string disconnect_policy = "autopilot";   // or "pass"
        public bool assistance = false;              // advisor + attack odds (assisted games are flagged)
        // How computer players change style during the match: "llm" (the Groq LLM coach; the server falls back
        // to its rules without a key), "rules" or "off". The seat's agent is the style it starts with.
        public string style_coach = "llm";

        // Joining instead of creating (main menu "Join a quest" / reconnect after a restart)
        public string join_match_id = "";
        public string join_token = "";
        public int join_seat = -1;                   // -1 = spectate, otherwise an open human seat
        public bool IsJoin { get { return !string.IsNullOrEmpty(join_match_id); } }

        // Matchmaking (main menu "Find a Match"): the server groups players and starts the match
        public bool queue = false;
        public int queue_players = 4;                // seats wanted, 2..6
        public float queue_fill_after = 20f;         // seconds before computer players fill empty seats (0 = never)
        public bool IsQueue { get { return queue && !IsJoin; } }
    }

    // --------------------------------------------------------------------- read-only HTTP data

    [Serializable]
    public class MatchSummary
    {
        public string match_id;
        public string source;
        public string status;
        public int player_count;
        public int map_seed;
        public int rounds;
        public double started_at;
        public int n_actions;
        public List<int> final_scores = new List<int>();
        public List<string> seats = new List<string>();
    }

    [Serializable]
    public class MatchList
    {
        public List<MatchSummary> matches = new List<MatchSummary>();
    }

    [Serializable]
    public class ReplayFrame
    {
        public int seq;
        public StateMessage state;
        public ResultMessage result;
        public List<EventMessage> events = new List<EventMessage>();
        public bool hash_ok = true;
        public string actor_type;
    }

    [Serializable]
    public class ReplayPayload
    {
        public string match_id;
        public string rules_version;
        public int map_seed;
        public string status;
        public bool verified;
        public List<ReplayFrame> frames = new List<ReplayFrame>();
        public List<int> final_scores = new List<int>();
        public int seat_changes;
    }

    [Serializable]
    public class CurvePoint
    {
        public int games;
        public float win_vs_greedy;
        public float ci_lo;
        public float ci_hi;
        public float margin_vs_greedy;
        public float win_vs_random;
        public bool best;
    }

    [Serializable]
    public class CurvePayload
    {
        public string model_id;
        public List<CurvePoint> points = new List<CurvePoint>();
    }

    [Serializable]
    public class HallOfFameEntry
    {
        public string name;
        public int wins;
        public int games;
        public float win_rate;
    }

    /// <summary>GET /halloffame: the merged CRDT leaderboard (wins per champion across every server).</summary>
    [Serializable]
    public class HallOfFamePayload
    {
        public List<HallOfFameEntry> leaders = new List<HallOfFameEntry>();
        public List<string> replicas = new List<string>();
    }

    [Serializable]
    public class RulebookSource
    {
        public string section;
        public float score;
    }

    /// <summary>GET /rules/ask?q=...: retrieval-augmented answer from the rulebook, with its sources.</summary>
    [Serializable]
    public class RulebookAnswer
    {
        public string question;
        public string answer;
        public bool found;
        public string mode;
        public List<RulebookSource> sources = new List<RulebookSource>();
    }
}

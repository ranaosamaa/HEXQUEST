using System;
using System.Collections.Generic;
using System.Text;
using UnityEngine;
using UnityEngine.EventSystems;

namespace HexQuest
{
    /// <summary>
    /// The client's brain during a match. It NEVER changes game state: it shows the latest authoritative
    /// StateMessage, lets the human pick one of the server's legal actions for a seat they control, sends it
    /// back, and plays the sounds and effects for results the server reports. The same code drives live play,
    /// spectating (no seats) and replays (ReplayConnection).
    /// </summary>
    public class GameController : MonoBehaviour
    {
        public event Action<StateMessage> MatchFinished;
        public event Action<string, bool> ConnectionProblem;     // message, hadState
        public event Action PauseRequested;
        public event Action InspectorRequested;

        public bool InputEnabled = true;
        public bool ReplayMode;

        IGameConnection conn;
        HexGridView grid;
        HudController hud;
        CameraController camCtrl;
        Camera cam;
        FxManager fx;

        StateMessage state;
        ActionType? pending;
        HexCoord? attackTarget;
        bool awaitingServer, finishedRaised, reconnecting;
        int lastActive = -2, lastTurnId = -1;
        float turnDeadline;                    // Time.unscaledTime when the current human turn expires (0 = none)
        string infoKind = "";

        // agent inspector data: every decision trace seen this match, per seat
        readonly Dictionary<int, List<DecisionMessage>> decisions = new Dictionary<int, List<DecisionMessage>>();
        public IDictionary<int, List<DecisionMessage>> Decisions { get { return decisions; } }
        public StateMessage State { get { return state; } }
        public IGameConnection Connection { get { return conn; } }

        public bool HasPending { get { return pending.HasValue; } }
        public bool IsMyTurn
        {
            get
            {
                return conn != null && state != null && !state.game_over && !reconnecting &&
                       state.your_seats != null && state.your_seats.Contains(state.active_player) &&
                       state.legal_actions.Count > 0;
            }
        }
        /// <summary>The seat the HUD shows: the one acting now if it is ours, else our main seat.</summary>
        int Me
        {
            get
            {
                if (state == null) return 0;
                if (state.your_seats != null && state.your_seats.Contains(state.active_player)) return state.active_player;
                if (state.your_seats != null && state.your_seats.Count > 0) return state.your_seats[0];
                return conn != null ? Mathf.Clamp(conn.LocalPlayerId, 0, state.players.Count - 1) : 0;
            }
        }
        public int LocalSeat { get { return Me; } }
        public bool IsSpectator { get { return state != null && (state.your_seats == null || state.your_seats.Count == 0); } }

        public void Init(HexGridView gridView, HudController hudController, CameraController cameraController,
                         Camera camera, FxManager effects)
        {
            grid = gridView; hud = hudController; camCtrl = cameraController; cam = camera; fx = effects;
            hud.ActionClicked += OnActionClicked;
            hud.PassClicked += SubmitPass;
            hud.CancelClicked += CancelSelection;
            hud.FocusClicked += FocusOnLeader;
            hud.StatsClicked += ShowStats;
            hud.SeatsClicked += ToggleSeats;
            hud.SeatActionClicked += OnSeatAction;
            hud.InspectorClicked += () => { if (InspectorRequested != null) InspectorRequested(); };
        }

        public void BeginMatch(IGameConnection connection, MatchConfig cfg)
        {
            EndMatch();
            conn = connection;
            conn.StateReceived += OnState;
            conn.ResultReceived += OnResult;
            conn.EventReceived += OnEvent;
            conn.SeatUpdated += OnSeatUpdate;
            conn.DecisionReceived += OnDecision;
            conn.StatusChanged += OnStatus;
            hud.ClearFeed();
            hud.HideInfo();
            hud.HideSeatPanel();
            hud.HideConnectionBanner();
            hud.SetReplayMode(ReplayMode);
            hud.SetBanner(ReplayMode ? "Loading the chronicle..." : cfg.IsJoin ? "Joining the quest..." : "Summoning the realm...");
            conn.Connect(cfg);
        }

        public void EndMatch()
        {
            if (conn != null)
            {
                conn.StateReceived -= OnState;
                conn.ResultReceived -= OnResult;
                conn.EventReceived -= OnEvent;
                conn.SeatUpdated -= OnSeatUpdate;
                conn.DecisionReceived -= OnDecision;
                conn.StatusChanged -= OnStatus;
                conn.Disconnect();
                conn = null;
            }
            if (grid != null) grid.Clear();
            if (hud != null && hud.Dice != null) hud.Dice.Hide();
            state = null; pending = null; attackTarget = null;
            awaitingServer = false; finishedRaised = false; reconnecting = false;
            lastActive = -2; lastTurnId = -1; turnDeadline = 0f;
            decisions.Clear();
            if (hud != null) { hud.SetTimer("", false); hud.HideConnectionBanner(); }
        }

        void OnDestroy() { EndMatch(); }

        /// <summary>Escape: cancel a half-made choice first, otherwise ask for the pause menu.</summary>
        public void HandleEscape()
        {
            if (hud.Dice.AwaitingRoll) { hud.Dice.Cancel(); return; }
            if (pending.HasValue || hud.InfoVisible || hud.SeatPanelVisible)
            {
                CancelSelection(); hud.HideInfo(); hud.HideSeatPanel(); return;
            }
            if (PauseRequested != null) PauseRequested();
        }

        // =============================================================== messages from the server

        void OnState(StateMessage s)
        {
            bool first = state == null;
            state = s;
            awaitingServer = false;
            pending = null;
            attackTarget = null;

            if (!grid.IsBuilt)
            {
                grid.Build(s, UIKit.Font);
                camCtrl.Frame(grid.WorldBounds);
            }
            grid.Refresh(s, first);
            grid.ClearHighlights();
            hud.Refresh(s, Me, null, IsMyTurn);
            if (hud.SeatPanelVisible) RefreshSeatPanel();

            bool myTurn = IsMyTurn;
            if (myTurn && s.deadline_seconds > 0f)
            {
                if (s.turn_id != lastTurnId || turnDeadline <= 0f) turnDeadline = Time.unscaledTime + s.deadline_seconds;
            }
            else turnDeadline = 0f;
            lastTurnId = s.turn_id;

            if (s.game_over)
            {
                hud.SetBanner(ReplayMode ? "The chronicle ends" : "The quest is over");
                hud.SetTimer("", false);
                if (!finishedRaised && !ReplayMode)
                {
                    finishedRaised = true;
                    if (MatchFinished != null) MatchFinished(s);
                }
            }
            else if (s.waiting_for_players)
            {
                hud.SetBanner("Waiting for the other players to connect...");
            }
            else if (myTurn)
            {
                string who = s.your_seats.Count > 1 ? s.players[s.active_player].name + ": your turn" : "Your turn - choose a deed";
                hud.SetBanner(who, lastActive != s.active_player);
                if (lastActive != s.active_player && !first) AudioManager.PlaySfx("turn", 0.8f, 0f);
                ShowSuggestion();
            }
            else
            {
                var actor = s.players[s.active_player];
                string how = actor.controller_type == "autopilot" ? " (autopilot)" : "";
                hud.SetBanner(actor.name + how + (actor.seat_type == SeatType.Human && how == "" ? " is deciding..." : " is plotting..."));
            }
            lastActive = s.active_player;
        }

        void ShowSuggestion()
        {
            if (state == null || !state.assistance || !state.has_suggestion || state.suggestion == null) return;
            var sug = state.suggestion;
            bool positional = sug.action_type == ActionType.Move || sug.action_type == ActionType.Claim ||
                              sug.action_type == ActionType.Reinforce || sug.action_type == ActionType.Attack;
            if (positional) grid.SetHighlight(sug.target, Highlight.Selected);
            hud.SetHint("Advisor suggests: " + sug.action_type + (positional ? " " + sug.target : "") +
                        (sug.action_type == ActionType.Attack ? "  (" + Mathf.RoundToInt(sug.odds * 100f) + "% to win)" : ""));
        }

        void OnResult(ResultMessage r)
        {
            if (!r.accepted)
            {
                awaitingServer = false;
                if (hud.Dice.IsShowing && !hud.Dice.AwaitingRoll) hud.Dice.Hide();
                hud.AddFeed(r.summary, true);
                if (r.error == "connection")
                {
                    if (ConnectionProblem != null) ConnectionProblem(r.summary, state != null);
                }
                else AudioManager.PlaySfx("error", 0.7f, 0f);
                return;
            }
            string tag = r.actor_type == "autopilot" ? " <i>(autopilot)</i>" : "";
            if (r.actor >= 0)
                hud.AddFeed("<color=#" + Palette.Hex(Palette.ForPlayer(r.actor)) + ">> </color>" + r.summary + tag);
            else
                hud.AddFeed(r.summary);
            if (r.actor < 0) return;
            bool othersTurn = !IsLocalSeat(r.actor);
            var res = r;
            if (r.action_type == ActionType.Attack && state != null)
            {
                var atk = state.players[Mathf.Clamp(r.actor, 0, state.players.Count - 1)];
                int defSeat = r.defender >= 0 && r.defender < state.players.Count ? r.defender : atk.player_id;
                if (IsLocalSeat(r.actor) || IsLocalSeat(defSeat))
                {
                    // a local human is in this fight: dice first (the server's real faces), then the board effects
                    var def = state.players[defSeat];
                    hud.Dice.Land(r, atk.name, Palette.ForPlayer(atk.player_id), def.name, Palette.ForPlayer(defSeat),
                                  () => { if (othersTurn) ShowTurnCaption(res); PlayEffects(res); });
                    return;
                }
                // nobody here is involved: no dice tray, the rolls are spelled out in the caption instead
                if (hud.Dice.IsShowing && !hud.Dice.AwaitingRoll) hud.Dice.Hide();
            }
            if (othersTurn) ShowTurnCaption(r);
            PlayEffects(r);
        }

        bool IsLocalSeat(int seat)
        {
            return state != null && state.your_seats != null && state.your_seats.Contains(seat);
        }

        /// <summary>Big centred text describing a turn someone else (agent, friend, autopilot) just made.</summary>
        void ShowTurnCaption(ResultMessage r)
        {
            if (state == null || r.actor < 0 || r.actor >= state.players.Count) return;
            string name = state.players[r.actor].name;
            string title, detail = "";
            float secs = 1.5f;
            switch (r.action_type)
            {
                case ActionType.Move: title = name + " moves"; break;
                case ActionType.Claim: title = name + " claims new land"; break;
                case ActionType.Reinforce: title = name + " reinforces a hex"; break;
                case ActionType.Gather: title = name + " gathers"; detail = "+" + r.amount + " coins"; break;
                case ActionType.Upgrade: title = name + " upgrades their gathering"; break;
                case ActionType.Attack:
                {
                    string defName = r.defender >= 0 && r.defender < state.players.Count ? state.players[r.defender].name : "a rival";
                    string defCol = Palette.Hex(Palette.ForPlayer(r.defender >= 0 ? r.defender : r.actor));
                    title = name + " attacks <color=#" + defCol + ">" + defName + "</color>!";
                    string outcome = r.won ? "<color=#" + Palette.Hex(Palette.Gold) + ">Captured!</color>"
                                           : "<color=#" + Palette.Hex(Palette.Danger) + ">Repelled</color>";
                    detail = "rolled " + Faces(r.dice_a, r.roll_a) + "   vs   " + Faces(r.dice_b, r.roll_b) + "   -   " + outcome;
                    secs = 2.2f;
                    break;
                }
                default:
                    title = name + " passes";
                    if (r.summary != null && (r.summary.Contains("time") || r.summary.Contains("away") || r.summary.Contains("failed")))
                        detail = r.summary;
                    break;
            }
            if (r.actor_type == "autopilot") detail = string.IsNullOrEmpty(detail) ? "(autopilot)" : detail + "   (autopilot)";
            hud.ShowAction(title, detail, Palette.ForPlayer(r.actor), secs);
        }

        static string Faces(List<int> dice, int total)
        {
            if (dice == null || dice.Count == 0) return total.ToString();
            if (dice.Count == 1) return dice[0].ToString();
            return string.Join(" + ", dice.ConvertAll(d => d.ToString()).ToArray()) + " = " + total;
        }

        void OnEvent(EventMessage e)
        {
            if (e.kind == "style_change")               // a coached agent changed its playing style
            {
                hud.AddFeed("<color=#" + Palette.Hex(Palette.ForPlayer(e.seat)) + ">STYLE</color>  " + e.summary);
                return;
            }
            hud.AddFeed("<color=#" + Palette.Hex(Palette.Gold) + ">EVENT</color>  " + e.summary);
            if (!grid.IsBuilt) return;
            AudioManager.PlaySfx(e.kind == "blocked_cells" ? "block" : "upgrade", 0.7f);
            Color c = e.kind == "blocked_cells" ? Palette.Danger : (e.delta > 0 ? Palette.Gold : Palette.Dim);
            foreach (var cell in e.cells) fx.Ring(grid.WorldPosition(cell), c, 0.4f, 1.6f, 0.9f);
            if (e.cells.Count > 0)
                fx.FloatText(grid.WorldPosition(e.cells[0]) + new Vector3(0f, 0.8f, 0f),
                             e.kind == "blocked_cells" ? "Blocked!" : (e.delta > 0 ? "Surge!" : "Depleted"), c, 1f);
        }

        void OnSeatUpdate(SeatUpdateMessage u)
        {
            if (!u.accepted)
            {
                hud.AddFeed("Seat change refused: " + Friendly(u.error), true);
                AudioManager.PlaySfx("error", 0.7f, 0f);
                return;
            }
            string name = state != null && u.seat >= 0 && u.seat < state.players.Count ? state.players[u.seat].name : "Seat " + (u.seat + 1);
            string text;
            switch (u.reason)
            {
                case "takeover": text = name + " is now played by a human"; break;
                case "handback": text = name + " was handed back to " + (string.IsNullOrEmpty(u.agent_spec) ? "an agent" : u.agent_spec); break;
                case "resume": text = name + ": the human is back in control"; break;
                case "disconnect": text = name + " disconnected" + (u.@new == "autopilot" ? " - autopilot takes over" : ""); break;
                case "reconnect": text = name + " reconnected"; break;
                case "join": text = name + " joined"; break;
                case "timeout_autopilot": case "disconnected_autopilot": text = name + " missed too many turns - autopilot plays"; break;
                case "dropout": text = name + " left the quest"; break;
                case "spectate": text = name + " is now spectating"; break;
                default: text = name + ": " + u.reason; break;
            }
            hud.AddFeed("<color=#" + Palette.Hex(Palette.ForPlayer(u.seat)) + ">SEAT</color>  " + text);
        }

        static string Friendly(string code)
        {
            switch (code)
            {
                case "mid_turn": return "that seat is in the middle of its turn - try again in a moment";
                case "not_authorised": return "only the host can take over agent seats";
                case "not_seat_owner": return "you do not control that seat";
                case "seat_taken": return "someone already controls that seat";
                case "seat_inactive": return "that hero has left the quest";
                case "match_over": return "the quest is over";
                default: return code;
            }
        }

        void OnDecision(DecisionMessage d)
        {
            List<DecisionMessage> list;
            if (!decisions.TryGetValue(d.seat, out list)) { list = new List<DecisionMessage>(); decisions[d.seat] = list; }
            list.Add(d);
            if (list.Count > 200) list.RemoveAt(0);
        }

        void OnStatus(ConnectionStatus status, string message)
        {
            switch (status)
            {
                case ConnectionStatus.Searching:
                    if (state == null) hud.SetBanner(message);
                    break;
                case ConnectionStatus.Reconnecting:
                    reconnecting = true;
                    hud.SetConnectionBanner(message, Palette.Danger);
                    break;
                case ConnectionStatus.Connected:
                    if (reconnecting) hud.AddFeed(message);
                    reconnecting = false;
                    hud.HideConnectionBanner();
                    break;
                case ConnectionStatus.Lost:
                    reconnecting = false;
                    hud.SetConnectionBanner(message, Palette.Danger);
                    break;
            }
            if (state != null) hud.Refresh(state, Me, pending, IsMyTurn);
        }

        void PlayEffects(ResultMessage r)
        {
            if (!grid.IsBuilt) return;
            Vector3 target = grid.WorldPosition(r.target);
            Vector3 hero = grid.LeaderPosition(r.actor, target);
            Color col = Palette.ForPlayer(r.actor);
            Vector3 up = new Vector3(0f, 0.55f, 0f);
            switch (r.action_type)
            {
                case ActionType.Move:
                    AudioManager.PlaySfx("move", 0.8f);
                    break;
                case ActionType.Claim:
                    AudioManager.PlaySfx("claim", 0.9f);
                    fx.Ring(target, col);
                    fx.FloatText(target + up, "Claimed", Palette.Cream, 0.9f);
                    break;
                case ActionType.Reinforce:
                    AudioManager.PlaySfx("reinforce", 0.9f);
                    fx.Spark(target, Palette.Gold, 1.2f);
                    fx.FloatText(target + up, "+1 soldier", Palette.Gold, 0.9f);
                    break;
                case ActionType.Attack:
                    AudioManager.PlaySfx("attack", 1f);
                    AudioManager.PlaySfx(r.won ? "claim" : "block", 0.8f);
                    fx.Slash(target, Color.white);
                    if (r.won) fx.Ring(target, col, 0.5f, 2.8f, 0.8f);
                    fx.FloatText(target + up, r.roll_a + "  vs  " + r.roll_b, Palette.Cream, 0.95f);
                    fx.FloatText(target + up * 1.9f, r.won ? "Captured!" : "Repelled", r.won ? Palette.Gold : Palette.Danger, 1.15f);
                    camCtrl.Shake(0.14f, 0.28f);
                    break;
                case ActionType.Gather:
                    AudioManager.PlaySfx("gather", 0.9f);
                    fx.CoinBurst(hero + up);
                    fx.FloatText(hero + up * 1.7f, "+" + r.amount, Palette.Gold, 1.2f);
                    break;
                case ActionType.Upgrade:
                    AudioManager.PlaySfx("upgrade", 0.9f);
                    fx.Spark(hero + up, Palette.Good, 1.5f);
                    fx.FloatText(hero + up * 1.9f, "Level up!", Palette.Good, 1.1f);
                    break;
                default:
                    AudioManager.PlaySfx("pass", 0.7f);
                    break;
            }
        }

        // =============================================================== input

        void Update()
        {
            UpdateTimer();
            if (state == null || !InputEnabled) return;
            if (!IsMyTurn || awaitingServer) return;
            if (hud.Dice.AwaitingRoll) return;                 // the dice tray owns Space / Enter / Esc now
            var focused = EventSystem.current != null ? EventSystem.current.currentSelectedGameObject : null;
            if (focused != null && focused.GetComponent<UnityEngine.UI.InputField>() != null) return;   // typing, not playing

            if (Input.GetKeyDown(KeyCode.Space)) SubmitPass();
            for (int i = 0; i < HudController.CardOrder.Length; i++)
                if (Input.GetKeyDown(KeyCode.Alpha1 + i)) OnActionClicked(HudController.CardOrder[i]);

            if (!pending.HasValue || !Input.GetMouseButtonDown(0)) return;
            if (EventSystem.current != null && EventSystem.current.IsPointerOverGameObject()) return;

            Vector2 world = cam.ScreenToWorldPoint(Input.mousePosition);
            HexCoord coord;
            if (!grid.TryPick(world, out coord)) return;

            var type = pending.Value;
            var matches = state.legal_actions.FindAll(a => a.action_type == type && a.target == coord);
            if (matches.Count == 0)
            {
                hud.SetBanner(type + " is not possible on that hex - pick a glowing one");
                return;
            }

            var chosen = matches[0];
            if (type == ActionType.Attack) chosen = StrongestAttacker(matches);

            if (type == ActionType.Attack)
            {
                // Rolling the dice is the confirmation: show the tray, the player presses Roll.
                attackTarget = coord;
                HighlightTargets(type);
                grid.SetHighlight(coord, Highlight.Selected);
                var me = state.players[state.active_player];
                int defSeat = OwnerOf(coord);
                string defName = defSeat >= 0 ? state.players[defSeat].name : "the defender";
                string odds = state.assistance && chosen.odds > 0f ? "Advisor: " + Mathf.RoundToInt(chosen.odds * 100f) + "% chance to win" : "";
                var pick = chosen;
                hud.Dice.ShowReady(me.name, Palette.ForPlayer(me.player_id), GarrisonAt(chosen.source),
                                   defName, Palette.ForPlayer(Mathf.Max(0, defSeat)), GarrisonAt(coord), odds,
                                   () => Submit(pick), CancelSelection);
                hud.SetBanner("Roll the dice to attack!");
                AudioManager.PlaySfx("ui_click", 0.8f);
                return;
            }
            Submit(chosen);
        }

        void UpdateTimer()
        {
            if (turnDeadline <= 0f || state == null || !IsMyTurn) { if (hud != null && turnDeadline <= 0f) hud.SetTimer("", false); return; }
            float left = Mathf.Max(0f, turnDeadline - Time.unscaledTime);
            hud.SetTimer(Mathf.CeilToInt(left) + "s", left <= 10f);
        }

        int GarrisonAt(HexCoord c)
        {
            foreach (var cell in state.cells) if (cell.coord == c) return cell.garrison;
            return 1;
        }

        int OwnerOf(HexCoord c)
        {
            foreach (var cell in state.cells) if (cell.coord == c) return cell.owner;
            return -1;
        }

        LegalAction StrongestAttacker(List<LegalAction> options)
        {
            LegalAction best = options[0];
            int bestGarrison = -1;
            foreach (var o in options)
                foreach (var c in state.cells)
                    if (c.coord == o.source && c.garrison > bestGarrison) { bestGarrison = c.garrison; best = o; }
            return best;
        }

        void OnActionClicked(ActionType type)
        {
            if (!InputEnabled || state == null) return;
            if (hud.Dice.AwaitingRoll) hud.Dice.Hide();
            if (!IsMyTurn || awaitingServer)
            {
                hud.SetBanner(state.game_over ? "The quest is over" : IsSpectator ? "You are watching - you control no seat" : "Wait for your turn");
                return;
            }

            if (!state.legal_actions.Exists(x => x.action_type == type))
            {
                hud.SetBanner(HudController.UnavailableReason(type, state, Me));
                AudioManager.PlaySfx("error", 0.5f, 0f);
                return;
            }

            if (type == ActionType.Gather || type == ActionType.Upgrade)
            {
                Submit(state.legal_actions.Find(x => x.action_type == type));
                return;
            }

            pending = type;
            attackTarget = null;
            hud.HideInfo();
            HighlightTargets(type);
            hud.Refresh(state, Me, pending, IsMyTurn);
            hud.SetBanner(type + ": click a glowing hex");
        }

        void HighlightTargets(ActionType type)
        {
            grid.ClearHighlights();
            foreach (var a in state.legal_actions)
                if (a.action_type == type)
                    grid.SetHighlight(a.target, type == ActionType.Attack ? Highlight.Attack : Highlight.Legal);
        }

        void CancelSelection()
        {
            if (state == null) return;
            if (hud.Dice.AwaitingRoll) hud.Dice.Hide();
            pending = null; attackTarget = null;
            grid.ClearHighlights();
            hud.Refresh(state, Me, null, IsMyTurn);
            if (IsMyTurn) { hud.SetBanner("Your turn - choose a deed"); ShowSuggestion(); }
        }

        void SubmitPass()
        {
            if (!InputEnabled || !IsMyTurn || awaitingServer || hud.Dice.AwaitingRoll) return;
            var a = state.legal_actions.Find(x => x.action_type == ActionType.Pass);
            if (a != null) Submit(a);
        }

        /// <summary>Screenshot tour only: if it is this client's turn, make a sensible move by itself
        /// (attack, claim, upgrade, gather, move, in that order of preference). Returns true if it moved.</summary>
        public bool AutoPlayOne(System.Random rng)
        {
            if (!IsMyTurn || awaitingServer || state == null || hud.Dice.AwaitingRoll) return false;
            foreach (var t in new[] { ActionType.Attack, ActionType.Claim, ActionType.Upgrade, ActionType.Gather, ActionType.Move })
            {
                var options = state.legal_actions.FindAll(x => x.action_type == t);
                if (options.Count == 0) continue;
                Submit(options[rng.Next(options.Count)]);
                return true;
            }
            SubmitPass();
            return true;
        }

        void Submit(LegalAction a)
        {
            awaitingServer = true;
            pending = null; attackTarget = null;
            grid.ClearHighlights();
            hud.SetBanner("Awaiting the realm...");
            hud.SetHint("");

            conn.SubmitAction(new ActionRequest
            {
                match_id = state.match_id,
                turn_id = state.turn_id,
                player_id = state.active_player,
                action_type = a.action_type,
                source = a.source,
                target = a.target,
                request_id = Guid.NewGuid().ToString(),
                expected_state_revision = state.state_revision,
            });
        }

        // =============================================================== seats

        void ToggleSeats()
        {
            if (state == null) return;
            if (hud.SeatPanelVisible) { hud.HideSeatPanel(); return; }
            hud.HideInfo();
            RefreshSeatPanel();
        }

        void RefreshSeatPanel()
        {
            hud.ShowSeatPanel(state, state.your_seats, conn != null && conn.IsHost,
                              conn != null && conn.SupportsSeatControl && !ReplayMode, conn != null ? conn.MatchId : "");
        }

        void OnSeatAction(int seat, string change)
        {
            if (conn == null || state == null) return;
            conn.RequestSeat(seat, change);
            AudioManager.PlaySfx("ui_click", 0.8f);
        }

        // =============================================================== info panels

        void FocusOnLeader()
        {
            if (state == null) return;
            camCtrl.FocusOn(grid.WorldPosition(state.players[Me].leader));
        }

        List<PlayerData> Standings()
        {
            var list = new List<PlayerData>(state.players);
            list.Sort((a, b) => b.score.CompareTo(a.score));
            return list;
        }

        static string Tag(int id) { return "<color=#" + Palette.Hex(Palette.Darken(Palette.ForPlayer(id), 0.72f)) + ">"; }

        void ShowStats()
        {
            if (state == null) return;
            if (hud.InfoVisible && infoKind == "stats") { hud.HideInfo(); return; }
            hud.HideSeatPanel();
            infoKind = "stats";
            var owned = new int[state.players.Count];
            foreach (var c in state.cells) if (c.owner >= 0) owned[c.owner]++;
            var sb = new StringBuilder();
            int rank = 1;
            foreach (var p in Standings())
                sb.Append(rank++).Append(".  ").Append(Tag(p.player_id)).Append(p.name).Append("</color>   ")
                  .Append(p.score).Append(" pts\n      ").Append(owned[p.player_id]).Append(" hexes, ")
                  .Append(p.resources).Append(" coins, gather Lv ").Append(p.gather_level).Append("\n");
            var R = state.rules ?? new RulesInfo();
            sb.Append("\nScore: ").Append(R.points_per_cell).Append(" per hex + ").Append(R.points_per_resource).Append(" per coin.");
            hud.ShowInfo("Scoreboard", sb.ToString());
        }
    }
}

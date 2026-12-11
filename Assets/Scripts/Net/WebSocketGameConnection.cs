using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net.WebSockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using UnityEngine;

namespace HexQuest
{
    /// <summary>
    /// IGameConnection backed by the Python server (ws://host:port/ws).
    ///
    /// Network work runs on background tasks; every message is queued and delivered from Update(),
    /// so the rest of the client (which touches GameObjects) only ever runs on Unity's main thread.
    ///
    /// Reconnect: the server keeps the match running when the socket drops. This connection remembers the
    /// match id and the secret seat token from JOINED, and after a drop it reconnects with backoff and sends
    /// JOIN {match_id, token}; the server answers with a SNAPSHOT that rebuilds the board. A heartbeat every
    /// few seconds detects silent network loss. The token is also saved, so "Resume last quest" works after
    /// the game itself was closed.
    ///
    /// Works in the Editor and desktop/mobile builds. System.Net.WebSockets does NOT work in WebGL.
    /// </summary>
    public class WebSocketGameConnection : MonoBehaviour, IGameConnection
    {
        public event Action<StateMessage> StateReceived;
        public event Action<ResultMessage> ResultReceived;
        public event Action<EventMessage> EventReceived;
        public event Action<SeatUpdateMessage> SeatUpdated;
        public event Action<DecisionMessage> DecisionReceived;
        public event Action<ConnectionStatus, string> StatusChanged;

        public string Url = "ws://127.0.0.1:8765/ws";
        public float HeartbeatSeconds = 4f;
        public float SilenceTimeoutSeconds = 14f;
        public float GiveUpAfterSeconds = 90f;

        readonly List<int> seats = new List<int>();
        public int LocalPlayerId { get { return seats.Count > 0 ? seats[0] : 0; } }
        public IList<int> LocalSeats { get { return seats; } }
        public bool IsHost { get; private set; }
        public string MatchId { get { return matchId ?? ""; } }
        public bool SupportsSeatControl { get { return true; } }

        [Serializable] class Envelope { public string type; }
        [Serializable] class ErrorMessage { public string message; public string code; }
        [Serializable] class StatusNotice { public string type = "_STATUS"; public string status; public string message; }

        [Serializable]
        class StartRequest
        {
            public string type = "START";
            public int player_count, board_radius, rounds, map_seed;
            public List<string> agents;
            public List<string> seats;
            public float human_turn_seconds;
            public string disconnect_policy;
            public bool assistance;
            public string style_coach;
            public string client_id, display_name;
        }

        [Serializable]
        class JoinRequest
        {
            public string type = "JOIN";
            public string match_id, token, client_id, display_name;
            public int seat = -1;
        }

        [Serializable]
        class QueueRequest
        {
            public string type = "QUEUE";
            public int players;
            public float fill_after;
            public string client_id, display_name;
        }

        [Serializable] class QueuedMessage { public string ticket_id; public int players, in_queue; public float waiting_seconds, fill_after; }
        [Serializable] class MatchFound { public string match_id, token, worker; public int seat, players; }
        [Serializable] class NoticeMessage { public string code, message; public float seconds; }
        [Serializable] class Versioned { public int seq; public int version; public string type; }

        [Serializable] class Ping { public string type = "HEARTBEAT"; }
        [Serializable] class Sync { public string type = "SYNC"; }

        [Serializable]
        class LocalNotice      // synthesised on the client for connection problems
        {
            public string type = "RESULT";
            public int actor = -1;
            public bool accepted = false;
            public string error = "connection";
            public string summary;
        }

        readonly ConcurrentQueue<string> inbox = new ConcurrentQueue<string>();
        readonly SemaphoreSlim sendLock = new SemaphoreSlim(1, 1);
        readonly object tokenLock = new object();
        ClientWebSocket socket;
        CancellationTokenSource cts;
        int session;
        string matchId, token;           // written by the receive task, read when reconnecting
        string clientIdCache, nameCache;
        int lastVersion = -1, lastSeq;   // versioned updates: drop anything older than what we have
        DateTime lastHeard = DateTime.UtcNow;
        float heartbeatTimer;

        // ------------------------------------------------------------------ IGameConnection

        public void Connect(MatchConfig cfg)
        {
            Disconnect();
            session++;
            while (inbox.TryDequeue(out _)) { }
            seats.Clear();
            IsHost = false;
            lastVersion = -1; lastSeq = 0;
            string clientId = UserSettings.ClientId, name = UserSettings.DisplayName;
            clientIdCache = clientId; nameCache = name;

            // Serialise on the main thread, before any await.
            string hello;
            if (cfg.IsJoin)
            {
                lock (tokenLock) { matchId = cfg.join_match_id; token = cfg.join_token; }
                hello = JoinJson(cfg.join_match_id, cfg.join_token, cfg.join_seat, clientId, name);
            }
            else if (cfg.IsQueue)
            {
                lock (tokenLock) { matchId = null; token = null; }
                hello = JsonUtility.ToJson(new QueueRequest
                {
                    players = Mathf.Clamp(cfg.queue_players, 2, 6), fill_after = Mathf.Max(0f, cfg.queue_fill_after),
                    client_id = clientId, display_name = name,
                });
            }
            else
            {
                lock (tokenLock) { matchId = null; token = null; }
                var seatSpecs = new List<string> { "human" };
                for (int i = 1; i < cfg.player_count; i++)
                {
                    string spec = i - 1 < cfg.agents.Count ? cfg.agents[i - 1] : "greedy";
                    seatSpecs.Add(spec == "human" ? "human" : "agent:" + spec);
                }
                hello = JsonUtility.ToJson(new StartRequest
                {
                    player_count = cfg.player_count, board_radius = cfg.board_radius,
                    rounds = cfg.rounds, map_seed = cfg.map_seed, agents = cfg.agents, seats = seatSpecs,
                    human_turn_seconds = cfg.human_turn_seconds, disconnect_policy = cfg.disconnect_policy,
                    assistance = cfg.assistance, style_coach = cfg.style_coach, client_id = clientId, display_name = name,
                });
            }
            Status(ConnectionStatus.Connecting, "Connecting to " + Url);
            _ = RunAsync(session, hello, clientId, name);
        }

        static string JoinJson(string id, string tok, int seat, string clientId, string name)
        {
            return JsonUtility.ToJson(new JoinRequest
            {
                match_id = id, token = tok ?? "", seat = string.IsNullOrEmpty(tok) ? seat : -1,
                client_id = clientId, display_name = name,
            });
        }

        public void SubmitAction(ActionRequest request)
        {
            var ws = socket;
            if (ws == null || ws.State != WebSocketState.Open)
            {
                Notice("Not connected to the server - your move was not sent.");
                return;
            }
            _ = SendAsync(ws, JsonUtility.ToJson(request), cts.Token, session);
        }

        public void RequestSeat(int seat, string change)
        {
            var ws = socket;
            if (ws == null || ws.State != WebSocketState.Open) { Notice("Not connected to the server."); return; }
            var req = new SeatRequest { match_id = MatchId, seat = seat, change = change, request_id = Guid.NewGuid().ToString() };
            _ = SendAsync(ws, JsonUtility.ToJson(req), cts.Token, session);
        }

        public void RequestSnapshot()
        {
            var ws = socket;
            if (ws != null && ws.State == WebSocketState.Open)
                _ = SendAsync(ws, JsonUtility.ToJson(new Sync()), cts.Token, session);
        }

        // ------------------------------------------------------------------ background tasks

        async Task RunAsync(int mySession, string firstHello, string clientId, string name)
        {
            var tokenSource = new CancellationTokenSource();
            cts = tokenSource;
            string hello = firstHello;
            bool everConnected = false;
            DateTime lostSince = DateTime.MinValue;
            int attempt = 0;

            while (mySession == session && !tokenSource.IsCancellationRequested)
            {
                var ws = new ClientWebSocket();
                socket = ws;
                try
                {
                    await ws.ConnectAsync(new Uri(Url), tokenSource.Token);
                    lastHeard = DateTime.UtcNow;
                    await SendAsync(ws, hello, tokenSource.Token, mySession);
                    if (everConnected) Status(ConnectionStatus.Connected, "Reconnected - board restored from the server");
                    everConnected = true;
                    attempt = 0;
                    lostSince = DateTime.MinValue;
                    await ReceiveLoop(ws, mySession, tokenSource.Token);
                }
                catch (OperationCanceledException) { }
                catch (Exception e)
                {
                    if (!everConnected && mySession == session)
                    {
                        Notice($"Cannot reach server at {Url}. Is it running?  ({e.Message})");
                        return;
                    }
                }
                finally { try { ws.Dispose(); } catch (Exception) { } }

                if (mySession != session || tokenSource.IsCancellationRequested) return;

                string id, tok;
                lock (tokenLock) { id = matchId; tok = token; }
                if (string.IsNullOrEmpty(id) || string.IsNullOrEmpty(tok))
                {
                    Notice("Server closed the connection.");
                    return;
                }
                if (lostSince == DateTime.MinValue) lostSince = DateTime.UtcNow;
                if ((DateTime.UtcNow - lostSince).TotalSeconds > GiveUpAfterSeconds)
                {
                    Status(ConnectionStatus.Lost, "Could not reconnect");
                    Notice("Connection lost and the server could not be reached again.");
                    return;
                }
                attempt++;
                Status(ConnectionStatus.Reconnecting, "Connection lost - reconnecting (attempt " + attempt + ")...");
                hello = JoinJson(id, tok, -1, clientId, name);
                try { await Task.Delay(Math.Min(5000, 500 * (1 << Math.Min(attempt, 4))), tokenSource.Token); }
                catch (OperationCanceledException) { return; }
            }
        }

        async Task ReceiveLoop(ClientWebSocket ws, int mySession, CancellationToken token)
        {
            var buffer = new byte[64 * 1024];
            using (var ms = new MemoryStream())
            {
                while (ws.State == WebSocketState.Open && !token.IsCancellationRequested)
                {
                    ms.SetLength(0);
                    WebSocketReceiveResult result;
                    do
                    {
                        result = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), token);
                        if (result.MessageType == WebSocketMessageType.Close) return;
                        ms.Write(buffer, 0, result.Count);
                    } while (!result.EndOfMessage);

                    lastHeard = DateTime.UtcNow;
                    if (mySession != session) return;
                    string json = Encoding.UTF8.GetString(ms.ToArray());
                    // Remember the seat token right away (JsonUtility is safe off the main thread) so a
                    // reconnect can use it even before Update() has processed the message.
                    if (json.Contains("\"JOINED\""))
                    {
                        var j = JsonUtility.FromJson<JoinedMessage>(json);
                        lock (tokenLock) { matchId = j.match_id; this.token = j.token; }
                    }
                    else if (json.Contains("\"MATCH_FOUND\""))
                    {
                        // Matchmaking finished: take the reserved seat right away with its token.
                        var f = JsonUtility.FromJson<MatchFound>(json);
                        lock (tokenLock) { matchId = f.match_id; this.token = f.token; }
                        await SendAsync(ws, JoinJson(f.match_id, f.token, -1, clientIdCache, nameCache), token, mySession);
                    }
                    inbox.Enqueue(json);
                }
            }
        }

        async Task SendAsync(ClientWebSocket ws, string json, CancellationToken token, int mySession)
        {
            bool locked = false;
            try
            {
                await sendLock.WaitAsync(token);      // WebSocket allows only one send at a time
                locked = true;
                var bytes = Encoding.UTF8.GetBytes(json);
                await ws.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, token);
            }
            catch (OperationCanceledException) { }
            catch (Exception)
            {
                // The receive loop notices the broken socket and reconnects; nothing to report here.
                try { ws.Abort(); } catch (Exception) { }
            }
            finally { if (locked) sendLock.Release(); }
        }

        void Notice(string text)
        {
            inbox.Enqueue(JsonUtility.ToJson(new LocalNotice { summary = text }));
        }

        void Status(ConnectionStatus status, string message)
        {
            inbox.Enqueue(JsonUtility.ToJson(new StatusNotice { status = status.ToString(), message = message }));
        }

        // ------------------------------------------------------------------ main thread

        void Update()
        {
            while (inbox.TryDequeue(out var json)) Dispatch(json);

            var ws = socket;
            if (ws == null || ws.State != WebSocketState.Open) return;
            heartbeatTimer += Time.unscaledDeltaTime;
            if (heartbeatTimer >= HeartbeatSeconds)
            {
                heartbeatTimer = 0f;
                _ = SendAsync(ws, JsonUtility.ToJson(new Ping()), cts.Token, session);
            }
            if ((DateTime.UtcNow - lastHeard).TotalSeconds > SilenceTimeoutSeconds)
            {
                lastHeard = DateTime.UtcNow;
                try { ws.Abort(); } catch (Exception) { }     // silent network loss: force a reconnect
            }
        }

        void Dispatch(string json)
        {
            string type = JsonUtility.FromJson<Envelope>(json).type;
            switch (type)
            {
                case "STATE":
                case "SNAPSHOT":
                    var st = JsonUtility.FromJson<StateMessage>(json);
                    // Versioned updates: a SNAPSHOT (join, resync, failover) is authoritative; a STATE older
                    // than one already applied is stale and ignored.
                    if (type == "STATE" && st.version < lastVersion) break;
                    lastVersion = st.version;
                    if (type == "SNAPSHOT") lastSeq = st.version;
                    seats.Clear();
                    if (st.your_seats != null) seats.AddRange(st.your_seats);
                    if (StateReceived != null) StateReceived(st);
                    break;
                case "RESULT":
                    var res = JsonUtility.FromJson<ResultMessage>(json);
                    if (res.accepted && res.actor >= 0 && res.seq > 0)
                    {
                        if (res.seq <= lastSeq) break;          // already contained in a snapshot
                        lastSeq = res.seq;
                    }
                    if (ResultReceived != null) ResultReceived(res);
                    break;
                case "QUEUED":
                    var q = JsonUtility.FromJson<QueuedMessage>(json);
                    if (StatusChanged != null)
                        StatusChanged(ConnectionStatus.Searching, "Searching for players: " + q.in_queue + " of " + q.players +
                            " waiting  (" + Mathf.FloorToInt(q.waiting_seconds) + " s" +
                            (q.fill_after > 0 ? ", computer players join after " + Mathf.RoundToInt(q.fill_after) + " s" : "") + ")");
                    break;
                case "MATCH_FOUND":
                    if (StatusChanged != null) StatusChanged(ConnectionStatus.Searching, "Match found - joining...");
                    break;
                case "QUEUE_CANCELLED":
                    if (StatusChanged != null) StatusChanged(ConnectionStatus.Lost, "Search cancelled");
                    break;
                case "NOTICE":
                    var nt = JsonUtility.FromJson<NoticeMessage>(json);
                    if (StatusChanged != null)
                        StatusChanged(nt.code == "failover" ? ConnectionStatus.Reconnecting : ConnectionStatus.Connected, nt.message);
                    break;
                case "EVENT":
                    if (EventReceived != null) EventReceived(JsonUtility.FromJson<EventMessage>(json));
                    break;
                case "DECISION":
                    if (DecisionReceived != null) DecisionReceived(JsonUtility.FromJson<DecisionMessage>(json));
                    break;
                case "SEAT_UPDATE":
                    if (SeatUpdated != null) SeatUpdated(JsonUtility.FromJson<SeatUpdateMessage>(json));
                    break;
                case "JOINED":
                    var j = JsonUtility.FromJson<JoinedMessage>(json);
                    IsHost = j.host;
                    seats.Clear();
                    seats.AddRange(j.seats);
                    UserSettings.RememberMatch(j.match_id, j.token);
                    if (StatusChanged != null) StatusChanged(ConnectionStatus.Connected, j.spectator ? "Watching as a spectator" : "Joined");
                    break;
                case "_STATUS":
                    var n = JsonUtility.FromJson<StatusNotice>(json);
                    ConnectionStatus cs;
                    if (Enum.TryParse(n.status, out cs) && StatusChanged != null) StatusChanged(cs, n.message);
                    break;
                case "ERROR":
                    var err = JsonUtility.FromJson<ErrorMessage>(json);
                    if (ResultReceived != null)
                        ResultReceived(new ResultMessage
                        {
                            accepted = false, actor = -1,
                            error = err.code == "no_such_match" || err.code == "bad_token" ? "connection" : err.code,
                            summary = "Server: " + err.message,
                        });
                    break;
            }
        }

        public void Disconnect()
        {
            session++;
            try
            {
                cts?.Cancel();
                socket?.Abort();
                socket?.Dispose();
            }
            catch (Exception) { }
            socket = null;
            cts = null;
        }

        void OnDestroy() => Disconnect();
    }
}

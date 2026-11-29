using System;
using System.Collections.Generic;

namespace HexQuest
{
    /// <summary>
    /// Everything the client needs from "the server". WebSocketGameConnection (real server),
    /// MockGameServer (offline practice) and ReplayConnection (saved matches) implement it;
    /// GameController only ever talks to this interface.
    /// </summary>
    public interface IGameConnection
    {
        event Action<StateMessage> StateReceived;
        event Action<ResultMessage> ResultReceived;
        event Action<EventMessage> EventReceived;
        event Action<SeatUpdateMessage> SeatUpdated;
        event Action<DecisionMessage> DecisionReceived;
        event Action<ConnectionStatus, string> StatusChanged;

        /// <summary>Main seat of this client (the one the HUD shows), or 0 for spectators.</summary>
        int LocalPlayerId { get; }
        /// <summary>All seats this client controls right now (empty for spectators and replays).</summary>
        IList<int> LocalSeats { get; }
        bool IsHost { get; }
        string MatchId { get; }
        /// <summary>True when seat control (takeover / handback) is possible on this connection.</summary>
        bool SupportsSeatControl { get; }

        void Connect(MatchConfig config);
        void SubmitAction(ActionRequest request);
        void RequestSeat(int seat, string change);
        void Disconnect();
    }
}

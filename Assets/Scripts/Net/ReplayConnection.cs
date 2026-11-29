using System;
using System.Collections.Generic;
using UnityEngine;

namespace HexQuest
{
    /// <summary>
    /// Replays a saved match through the SAME client code as live play (proposal section 10): the server
    /// re-simulates the stored action log (GET /matches/{id}/replay, hash-checked) and this connection feeds
    /// the frames to GameController as RESULT / EVENT / STATE messages. Nothing here changes game state;
    /// stepping backwards simply shows an earlier authoritative frame.
    /// </summary>
    public class ReplayConnection : MonoBehaviour, IGameConnection
    {
        public event Action<StateMessage> StateReceived;
        public event Action<ResultMessage> ResultReceived;
        public event Action<EventMessage> EventReceived;
        public event Action<SeatUpdateMessage> SeatUpdated { add { } remove { } }
        public event Action<DecisionMessage> DecisionReceived { add { } remove { } }
        public event Action<ConnectionStatus, string> StatusChanged { add { } remove { } }
        public event Action<int, int> FrameChanged;           // index, count

        static readonly List<int> NoSeats = new List<int>();
        public int LocalPlayerId => 0;
        public IList<int> LocalSeats => NoSeats;
        public bool IsHost => false;
        public string MatchId => data != null ? data.match_id : "";
        public bool SupportsSeatControl => false;

        public static readonly float[] Speeds = { 0.5f, 1f, 2f, 4f, 8f };
        public float StepSeconds = 0.9f;
        public bool Playing { get; private set; }
        public int SpeedIndex { get; private set; } = 1;
        public int Index { get; private set; } = -1;
        public int Count { get { return data != null ? data.frames.Count : 0; } }
        public ReplayPayload Data { get { return data; } }

        ReplayPayload data;
        float timer;

        public void Load(ReplayPayload payload) { data = payload; Index = -1; Playing = false; }

        public void Connect(MatchConfig config)
        {
            timer = 0f;
            if (data == null || data.frames.Count == 0)
            {
                if (ResultReceived != null)
                    ResultReceived(new ResultMessage { accepted = false, actor = -1, error = "connection", summary = "This replay has no frames." });
                return;
            }
            Show(0, false);
            Playing = true;
        }

        public void SubmitAction(ActionRequest request) { }
        public void RequestSeat(int seat, string change) { }
        public void Disconnect() { Playing = false; }

        public void TogglePlay()
        {
            if (Index >= Count - 1) Show(0, false);
            Playing = !Playing;
            timer = 0f;
            Changed();
        }

        public void Step(int delta)
        {
            Playing = false;
            Show(Index + delta, delta > 0);
        }

        public void JumpTo(int index)
        {
            Playing = false;
            Show(index, false);
        }

        public void CycleSpeed()
        {
            SpeedIndex = (SpeedIndex + 1) % Speeds.Length;
            Changed();
        }

        void Show(int i, bool withEffects)
        {
            if (data == null || data.frames.Count == 0) return;
            i = Mathf.Clamp(i, 0, data.frames.Count - 1);
            Index = i;
            var f = data.frames[i];
            if (withEffects && i > 0)
            {
                if (ResultReceived != null && f.result != null) ResultReceived(f.result);
                if (EventReceived != null && f.events != null) foreach (var e in f.events) EventReceived(e);
            }
            if (StateReceived != null) StateReceived(f.state);
            Changed();
        }

        void Changed() { if (FrameChanged != null) FrameChanged(Index, Count); }

        void Update()
        {
            if (!Playing || data == null) return;
            timer += Time.unscaledDeltaTime * Speeds[SpeedIndex];
            if (timer < StepSeconds) return;
            timer = 0f;
            if (Index < Count - 1) Show(Index + 1, true);
            else { Playing = false; Changed(); }
        }
    }
}

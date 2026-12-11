using System;
using System.Collections.Generic;
using System.Text;
using UnityEngine;
using UnityEngine.UI;

namespace HexQuest
{
    /// <summary>
    /// Agent inspector (proposal section 10): for every seat its controller, agent and model version and
    /// decision latency; for the selected seat its latest decision - the shortlist of candidate actions with
    /// their values (Greedy / Learner: one-step values, Planner: rollout averages), and the trace details
    /// (Tactician: its BDI beliefs, desires and committed intention; a coached agent: its current style, the coach
    /// and the reason it gave), and where the agent sits in the agent taxonomy. Below, the deployed Learner's training
    /// curve, fetched read-only from the server. Everything shown comes from the server; nothing here
    /// influences play.
    /// </summary>
    public class InspectorScreen : UiScreen
    {
        public Action CloseClicked;
        public Action<Action<CurvePayload>> FetchCurve;            // set by AppFlow

        RectTransform seatList, candList, chart;
        Text headline, detailText, chartTitle, chartNote;
        StateMessage state;
        IDictionary<int, List<DecisionMessage>> decisions;
        int selected = -1, historyOffset;

        protected override void OnBuild(RectTransform root)
        {
            var dim = UIKit.NewRect("Dim", root).Stretch();
            dim.gameObject.AddComponent<Image>().color = new Color(0.02f, 0.03f, 0.08f, 0.82f);
            var panel = UIKit.Panel(root, "Panel");
            panel.Place(UIKit.MC, UIKit.MC, Vector2.zero, new Vector2(1700f, 960f));

            var title = UIKit.AddText(panel, "Agent Inspector", 56, Palette.Cream, TextAnchor.MiddleCenter, true).Shadow(3f);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -30f), new Vector2(900f, 76f));
            UIKit.Divider(panel, 700f, UIKit.TC, new Vector2(0f, -108f));

            seatList = UIKit.NewRect("Seats", panel).Place(UIKit.TL, UIKit.TL, new Vector2(40f, -130f), new Vector2(520f, 700f));

            headline = UIKit.AddText(panel, "", 32, Palette.Gold, TextAnchor.MiddleLeft, true).Shadow(2f);
            headline.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(600f, -130f), new Vector2(1060f, 48f));
            candList = UIKit.NewRect("Candidates", panel).Place(UIKit.TL, UIKit.TL, new Vector2(600f, -186f), new Vector2(560f, 300f));
            detailText = UIKit.AddText(panel, "", 21, Palette.Cream, TextAnchor.UpperLeft, false).Shadow(1.2f);
            detailText.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(1190f, -186f), new Vector2(470f, 330f));
            detailText.verticalOverflow = VerticalWrapMode.Truncate;

            var older = UIKit.Button(panel, "Older", "< Older", () => Page(1), false, 22);
            ((RectTransform)older.transform).Place(UIKit.TL, UIKit.TL, new Vector2(600f, -500f), new Vector2(170f, 52f));
            var newer = UIKit.Button(panel, "Newer", "Newer >", () => Page(-1), false, 22);
            ((RectTransform)newer.transform).Place(UIKit.TL, UIKit.TL, new Vector2(790f, -500f), new Vector2(170f, 52f));

            chartTitle = UIKit.AddText(panel, "Oracle training curve", 28, Palette.Gold, TextAnchor.MiddleLeft, true).Shadow(2f);
            chartTitle.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(600f, -568f), new Vector2(1060f, 40f));
            var chartBox = UIKit.NewRect("ChartBox", panel).Place(UIKit.TL, UIKit.TL, new Vector2(600f, -612f), new Vector2(1060f, 220f));
            chartBox.gameObject.AddComponent<Image>().color = new Color(0f, 0f, 0f, 0.28f);
            chart = UIKit.NewRect("Chart", chartBox).Stretch(10f);
            chartNote = UIKit.AddText(panel, "", 20, Palette.Dim, TextAnchor.UpperLeft, false);
            chartNote.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(600f, -840f), new Vector2(1060f, 40f));

            var close = UIKit.Button(panel, "Close", "Close", () => { if (CloseClicked != null) CloseClicked(); }, true, 32);
            ((RectTransform)close.transform).Place(UIKit.BC, UIKit.BC, new Vector2(-560f, 30f), new Vector2(300f, 76f));
        }

        public void Present(StateMessage s, IDictionary<int, List<DecisionMessage>> traces)
        {
            state = s;
            decisions = traces;
            if (selected < 0 || s == null || selected >= s.players.Count)
            {
                selected = -1;
                if (s != null) for (int i = 0; i < s.players.Count; i++) if (s.players[i].seat_type == SeatType.Agent) { selected = i; break; }
                if (selected < 0) selected = 0;
            }
            historyOffset = 0;
            BuildSeats();
            ShowSeat(selected);
            chartNote.text = "Loading the training curve from the server...";
            ClearChart();
            if (FetchCurve != null) FetchCurve(DrawCurve);
        }

        // ------------------------------------------------------------------ seats

        static float Percentile(List<float> xs, float q)
        {
            if (xs.Count == 0) return 0f;
            var ys = new List<float>(xs);
            ys.Sort();
            return ys[Mathf.Min(ys.Count - 1, (int)(q * ys.Count))];
        }

        List<DecisionMessage> For(int seat)
        {
            List<DecisionMessage> l;
            return decisions != null && decisions.TryGetValue(seat, out l) ? l : new List<DecisionMessage>();
        }

        void BuildSeats()
        {
            foreach (Transform c in seatList) Destroy(c.gameObject);
            if (state == null) return;
            for (int i = 0; i < state.players.Count; i++)
            {
                var p = state.players[i];
                var list = For(i);
                var lat = new List<float>();
                foreach (var d in list) lat.Add(d.latency_ms);
                int seat = i;
                var row = UIKit.NewRect("Seat " + i, seatList).Place(UIKit.TL, UIKit.TL, new Vector2(0f, -i * 114f), new Vector2(520f, 106f));
                var bg = UIKit.Img(row, "ui_chip", new Color(1f, 1f, 1f, i == selected ? 0.95f : 0.45f));
                var btn = row.gameObject.AddComponent<UiButton>();
                btn.Target = bg;
                btn.Clicked = () => { selected = seat; historyOffset = 0; BuildSeats(); ShowSeat(seat); };
                var hex = UIKit.NewRect("Hex", row).Place(UIKit.ML, UIKit.MC, new Vector2(38f, 0f), new Vector2(44f, 50f));
                UIKit.Img(hex, "ui_hex_rim", Color.white, false);
                UIKit.Img(UIKit.NewRect("Face", hex).Stretch(), "ui_hex_face", Palette.ForPlayer(i), false);
                var name = UIKit.AddText(row, p.name, 26, Palette.Cream, TextAnchor.UpperLeft, false).Shadow(1.5f);
                name.rectTransform.StretchXY(76f, 60f, 10f, 8f);
                string ctl = p.seat_type == SeatType.Human
                    ? (p.controller_type == "autopilot" ? "human seat - autopilot" : "human")
                    : p.controller_id + (string.IsNullOrEmpty(p.model_version) ? "" : "  model " + p.model_version);
                var a = UIKit.AddText(row, ctl, 19, Palette.Dim, TextAnchor.MiddleLeft, false);
                a.rectTransform.StretchXY(76f, 32f, 10f, 44f);
                string stats = list.Count == 0 ? "no agent decisions yet"
                    : list.Count + " decisions   p50 " + Percentile(lat, 0.5f).ToString("0.0") + " ms   p95 " + Percentile(lat, 0.95f).ToString("0.0") + " ms";
                var b = UIKit.AddText(row, stats, 19, Palette.Gold, TextAnchor.LowerLeft, false);
                b.rectTransform.StretchXY(76f, 8f, 10f, 66f);
            }
        }

        void Page(int delta)
        {
            var list = For(selected);
            historyOffset = Mathf.Clamp(historyOffset + delta, 0, Mathf.Max(0, list.Count - 1));
            ShowSeat(selected);
        }

        void ShowSeat(int seat)
        {
            foreach (Transform c in candList) Destroy(c.gameObject);
            var list = For(seat);
            string who = state != null && seat < state.players.Count ? state.players[seat].name : "Seat " + (seat + 1);
            if (list.Count == 0)
            {
                headline.text = who;
                detailText.text = state != null && seat < state.players.Count && state.players[seat].seat_type == SeatType.Human
                    ? "A human controls this seat. Human moves carry no decision trace.\n\nTake the seat over or hand it back from the Seats panel."
                    : "No decision recorded yet. Traces arrive as the agent plays (they are not part of replays).";
                return;
            }
            var d = list[list.Count - 1 - historyOffset];
            headline.text = who + "  -  round " + d.round + ", turn " + d.turn_id + "   (" + (historyOffset + 1) + " of " + list.Count + " back)";

            float max = 0f, min = 0f;
            foreach (var c in d.candidates) { max = Mathf.Max(max, c.value); min = Mathf.Min(min, c.value); }
            float span = Mathf.Max(1e-3f, max - Mathf.Min(0f, min));
            for (int i = 0; i < d.candidates.Count && i < 6; i++)
            {
                var c = d.candidates[i];
                var row = UIKit.NewRect("Cand " + i, candList).Place(UIKit.TL, UIKit.TL, new Vector2(0f, -i * 50f), new Vector2(560f, 44f));
                var barBg = UIKit.NewRect("BarBg", row).Place(UIKit.ML, UIKit.ML, new Vector2(0f, 0f), new Vector2(560f, 40f));
                barBg.gameObject.AddComponent<Image>().color = new Color(1f, 1f, 1f, 0.06f);
                float w = 560f * Mathf.Clamp01((c.value - Mathf.Min(0f, min)) / span);
                var bar = UIKit.NewRect("Bar", row).Place(UIKit.ML, UIKit.ML, new Vector2(0f, 0f), new Vector2(Mathf.Max(6f, w), 40f));
                bar.gameObject.AddComponent<Image>().color = i == 0 ? Palette.WithAlpha(Palette.Gold, 0.75f) : new Color(0.45f, 0.55f, 0.85f, 0.55f);
                var t = UIKit.AddText(row, (i == 0 ? "> " : "   ") + c.label + "   " + c.value.ToString("0.000"), 22, Color.white, TextAnchor.MiddleLeft, false).Shadow(1.5f);
                t.rectTransform.StretchXY(10f, 0f, 6f, 0f);
            }

            var sb = new StringBuilder();
            sb.Append("<color=#F5C451>").Append(d.controller_id).Append("</color>  (").Append(d.actor_type).Append(")\n");
            if (!string.IsNullOrEmpty(d.agent_type))
            {
                sb.Append("<color=#9FD3FF>").Append(d.agent_type);
                if (!string.IsNullOrEmpty(d.architecture)) sb.Append("  -  ").Append(d.architecture);
                sb.Append("</color>\n");
            }
            if (!string.IsNullOrEmpty(d.model_version)) sb.Append("model ").Append(d.model_version).Append('\n');
            sb.Append("latency ").Append(d.latency_ms.ToString("0.0")).Append(" ms\n");
            sb.Append("chose: ").Append(d.summary).Append("\n\n");
            int shown = 0;
            foreach (var kv in d.details)
            {
                if (kv.key.EndsWith("architecture")) continue;          // already in the header line
                if (shown++ >= 16) { sb.Append("..."); break; }
                sb.Append(kv.key).Append(": <color=#B7A98B>").Append(kv.value).Append("</color>\n");
            }
            if (d.candidates.Count == 0) sb.Append("\n(This agent does not score alternatives.)");
            detailText.text = sb.ToString();
        }

        // ------------------------------------------------------------------ learning curve

        void ClearChart() { foreach (Transform c in chart) Destroy(c.gameObject); }

        Image Box(Transform parent, Vector2 pos, Vector2 size, Color color)
        {
            var rt = UIKit.NewRect("Mark", parent);
            rt.anchorMin = rt.anchorMax = Vector2.zero;
            rt.pivot = new Vector2(0.5f, 0f);
            rt.anchoredPosition = pos;
            rt.sizeDelta = size;
            var img = rt.gameObject.AddComponent<Image>();
            img.color = color;
            img.raycastTarget = false;
            return img;
        }

        void DrawCurve(CurvePayload curve)
        {
            ClearChart();
            if (curve == null || curve.points == null || curve.points.Count == 0)
            {
                chartNote.text = "No training curve available (offline mode, or the Oracle has not been trained yet).";
                return;
            }
            chartTitle.text = "Oracle training curve  -  model " + curve.model_id;
            float W = chart.rect.width > 10f ? chart.rect.width : 1040f, H = chart.rect.height > 10f ? chart.rect.height : 200f;
            int maxG = Mathf.Max(1, curve.points[curve.points.Count - 1].games);
            Box(chart, new Vector2(W * 0.5f, H * 0.5f), new Vector2(W, 2f), new Color(1f, 1f, 1f, 0.25f));   // 50% line
            foreach (var p in curve.points)
            {
                float x = 8f + (W - 16f) * p.games / maxG;
                Box(chart, new Vector2(x, H * p.ci_lo), new Vector2(4f, Mathf.Max(2f, H * (p.ci_hi - p.ci_lo))),
                    new Color(0.45f, 0.6f, 1f, 0.45f));
                Box(chart, new Vector2(x, H * p.win_vs_greedy - 6f), new Vector2(12f, 12f), p.best ? Palette.Gold : Palette.Cream);
            }
            var last = curve.points[curve.points.Count - 1];
            var first = curve.points[0];
            chartNote.text = "Win rate vs the Warlord on checkpoint-selection seeds (bars = 95% CI; gold = best checkpoint). " +
                             "Untrained " + Mathf.RoundToInt(first.win_vs_greedy * 100f) + "%  ->  after " + last.games + " games " +
                             Mathf.RoundToInt(last.win_vs_greedy * 100f) + "%.  Middle line = 50%.";
        }

        public override bool OnEscape()
        {
            if (CloseClicked != null) CloseClicked();
            return true;
        }
    }
}

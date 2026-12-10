using System;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace HexQuest
{
    /// <summary>Saved-match browser: lists matches stored by the server (GET /matches) and opens one.</summary>
    public class ReplayListScreen : UiScreen
    {
        public Action BackClicked;
        public Action<string> MatchChosen;
        public Action<Action<MatchList, string>> FetchList;      // set by AppFlow
        public Action<Action<HallOfFamePayload, string>> FetchHall;   // set by AppFlow (CRDT leaderboard)

        RectTransform list;
        Text status, hall;
        int page;
        MatchList current;
        const int PerPage = 8;

        protected override void OnBuild(RectTransform root)
        {
            var title = UIKit.AddText(root, "Chronicles", 64, Palette.Cream, TextAnchor.MiddleCenter, true).Shadow(3f);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -36f), new Vector2(1200f, 90f));
            UIKit.Divider(root, 760f, UIKit.TC, new Vector2(0f, -130f));

            var panel = UIKit.Panel(root, "ListPanel");
            panel.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -170f), new Vector2(1560f, 760f));
            var head = UIKit.AddText(panel, "Saved quests - every match the server played, replayed from its action log",
                                     28, Palette.Gold, TextAnchor.MiddleLeft, false).Shadow(1.5f);
            head.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(50f, -26f), new Vector2(1400f, 50f));
            list = UIKit.NewRect("Rows", panel).Place(UIKit.TL, UIKit.TL, new Vector2(40f, -90f), new Vector2(1480f, 600f));
            status = UIKit.AddText(panel, "", 26, Palette.Dim, TextAnchor.MiddleCenter, false);
            status.rectTransform.Place(UIKit.BC, UIKit.BC, new Vector2(0f, 20f), new Vector2(900f, 44f));

            var prev = UIKit.Button(panel, "Prev", "< Newer", () => Page(-1), false, 24);
            ((RectTransform)prev.transform).Place(UIKit.BL, UIKit.BL, new Vector2(40f, 14f), new Vector2(200f, 56f));
            var next = UIKit.Button(panel, "Next", "Older >", () => Page(1), false, 24);
            ((RectTransform)next.transform).Place(UIKit.BR, UIKit.BR, new Vector2(-40f, 14f), new Vector2(200f, 56f));

            var back = UIKit.Button(root, "Back", "Back", () => { if (BackClicked != null) BackClicked(); }, false, 36, "cancel");
            ((RectTransform)back.transform).Place(UIKit.BL, UIKit.BL, new Vector2(60f, 50f), new Vector2(320f, 96f));
            var refresh = UIKit.Button(root, "Refresh", "Refresh", Reload, true, 36, "dice");
            ((RectTransform)refresh.transform).Place(UIKit.BR, UIKit.BR, new Vector2(-60f, 50f), new Vector2(360f, 96f));

            // Hall of Fame: wins per champion, merged from every game server's replica (a CRDT)
            hall = UIKit.AddText(root, "", 26, Palette.Gold, TextAnchor.MiddleCenter, false).Shadow(1.5f);
            hall.rectTransform.Place(UIKit.BC, UIKit.BC, new Vector2(0f, 74f), new Vector2(1080f, 70f));
            hall.horizontalOverflow = HorizontalWrapMode.Wrap;
        }

        void ReloadHall()
        {
            hall.text = "";
            if (UserSettings.UseMock || FetchHall == null) return;
            FetchHall((h, err) =>
            {
                if (hall == null || h == null || h.leaders == null || h.leaders.Count == 0) return;
                var parts = new List<string>();
                for (int i = 0; i < h.leaders.Count && i < 5; i++)
                {
                    var e = h.leaders[i];
                    parts.Add(e.name + " " + e.wins + (e.wins == 1 ? " win" : " wins"));
                }
                hall.text = "<b>Hall of Fame</b>    " + string.Join("   -   ", parts.ToArray()) +
                            "\n<size=20><color=#B7A98B>merged from " + h.replicas.Count +
                            (h.replicas.Count == 1 ? " server" : " servers") + "</color></size>";
            });
        }

        protected override void OnOpen() { Reload(); }

        void Reload()
        {
            ReloadHall();
            page = 0;
            foreach (Transform c in list) Destroy(c.gameObject);
            status.text = UserSettings.UseMock ? "Replays come from the game server. Turn off offline mode in Settings." : "Asking the server...";
            if (UserSettings.UseMock || FetchList == null) return;
            FetchList((ml, err) =>
            {
                current = ml;
                if (ml == null) { status.text = "Server not reachable: " + err; return; }
                Draw();
            });
        }

        void Page(int d)
        {
            if (current == null) return;
            int pages = Mathf.Max(1, (current.matches.Count + PerPage - 1) / PerPage);
            page = Mathf.Clamp(page + d, 0, pages - 1);
            Draw();
        }

        void Draw()
        {
            foreach (Transform c in list) Destroy(c.gameObject);
            if (current.matches.Count == 0) { status.text = "No saved matches yet - play one first."; return; }
            int pages = (current.matches.Count + PerPage - 1) / PerPage;
            status.text = "Page " + (page + 1) + " of " + pages + "   (" + current.matches.Count + " matches)";
            for (int k = 0; k < PerPage; k++)
            {
                int i = page * PerPage + k;
                if (i >= current.matches.Count) break;
                var m = current.matches[i];
                var row = UIKit.NewRect("Match", list).Place(UIKit.TL, UIKit.TL, new Vector2(0f, -k * 74f), new Vector2(1480f, 66f));
                var bg = UIKit.Img(row, "ui_chip", new Color(1f, 1f, 1f, 0.55f));
                var btn = row.gameObject.AddComponent<UiButton>();
                btn.Target = bg;
                string id = m.match_id;
                btn.Clicked = () => { if (MatchChosen != null) MatchChosen(id); };
                var when = DateTimeOffset.FromUnixTimeSeconds((long)m.started_at).ToLocalTime().ToString("dd MMM HH:mm");
                string scores = m.final_scores.Count > 0 ? string.Join(" / ", m.final_scores.ConvertAll(x => x.ToString()).ToArray()) : "-";
                var t = UIKit.AddText(row, "<color=#F5C451>" + when + "</color>   " + m.match_id + "   " + m.source + "  " + m.status,
                                      24, Palette.Cream, TextAnchor.MiddleLeft, false).Shadow(1.2f);
                t.rectTransform.StretchXY(24f, 0f, 760f, 0f);
                var seats = UIKit.AddText(row, string.Join(", ", m.seats.ToArray()) + "    " + m.n_actions + " moves    scores " + scores,
                                          21, Palette.Dim, TextAnchor.MiddleRight, false);
                seats.rectTransform.StretchXY(700f, 0f, 24f, 0f);
            }
        }

        public override bool OnEscape()
        {
            if (BackClicked != null) BackClicked();
            return true;
        }
    }

    /// <summary>Replay transport bar shown over the board: play/pause, step, speed, scrub, exit.</summary>
    public class ReplayBarScreen : UiScreen
    {
        public Action ExitClicked;
        ReplayConnection replay;
        Text counter, verified;
        UiButton playButton;
        UiSlider scrub;
        UiButton speedButton;
        bool scrubbing;

        protected override void OnBuild(RectTransform root)
        {
            var bar = UIKit.Panel(root, "ReplayBar");
            bar.Place(UIKit.BC, UIKit.BC, new Vector2(0f, 18f), new Vector2(1500f, 150f));

            var first = UIKit.Button(bar, "First", "|<", () => { if (replay) replay.JumpTo(0); }, false, 34);
            ((RectTransform)first.transform).Place(UIKit.ML, UIKit.MC, new Vector2(70f, 10f), new Vector2(90f, 80f));
            var back = UIKit.Button(bar, "Back", "<", () => { if (replay) replay.Step(-1); }, false, 40);
            ((RectTransform)back.transform).Place(UIKit.ML, UIKit.MC, new Vector2(170f, 10f), new Vector2(90f, 80f));
            playButton = UIKit.Button(bar, "Play", "Pause", () => { if (replay) replay.TogglePlay(); }, true, 32, "play");
            ((RectTransform)playButton.transform).Place(UIKit.ML, UIKit.MC, new Vector2(330f, 10f), new Vector2(210f, 84f));
            var fwd = UIKit.Button(bar, "Fwd", ">", () => { if (replay) replay.Step(1); }, false, 40);
            ((RectTransform)fwd.transform).Place(UIKit.ML, UIKit.MC, new Vector2(490f, 10f), new Vector2(90f, 80f));
            speedButton = UIKit.Button(bar, "Speed", "1x", () => { if (replay) replay.CycleSpeed(); }, false, 30);
            ((RectTransform)speedButton.transform).Place(UIKit.ML, UIKit.MC, new Vector2(610f, 10f), new Vector2(120f, 80f));

            scrub = UIKit.Slider(bar, "Scrub", 0f, v => { if (replay != null && replay.Count > 0) { scrubbing = true; replay.JumpTo(Mathf.RoundToInt(v * (replay.Count - 1))); scrubbing = false; } },
                                 new Vector2(520f, 34f));
            ((RectTransform)scrub.transform).Place(UIKit.ML, UIKit.MC, new Vector2(960f, 24f), new Vector2(520f, 34f));
            counter = UIKit.AddText(bar, "", 24, Palette.Cream, TextAnchor.MiddleCenter, false).Shadow(1.5f);
            counter.rectTransform.Place(UIKit.ML, UIKit.MC, new Vector2(960f, -26f), new Vector2(520f, 36f));
            verified = UIKit.AddText(bar, "", 22, Palette.Good, TextAnchor.MiddleCenter, false).Shadow(1.5f);
            verified.rectTransform.Place(UIKit.MR, UIKit.MC, new Vector2(-150f, 30f), new Vector2(260f, 40f));

            var exit = UIKit.Button(bar, "Exit", "Exit", () => { if (ExitClicked != null) ExitClicked(); }, false, 28, "door");
            ((RectTransform)exit.transform).Place(UIKit.MR, UIKit.MC, new Vector2(-30f, -26f), new Vector2(220f, 64f));
        }

        public void Bind(ReplayConnection r)
        {
            if (replay != null) replay.FrameChanged -= OnFrame;
            replay = r;
            replay.FrameChanged += OnFrame;
            bool ok = r.Data != null && r.Data.verified;
            verified.text = ok ? "Hash-verified replay" : "WARNING: hash mismatch";
            verified.color = ok ? Palette.Good : Palette.Danger;
            OnFrame(r.Index, r.Count);
        }

        void OnFrame(int index, int count)
        {
            counter.text = "move " + Mathf.Max(0, index) + " / " + Mathf.Max(0, count - 1) +
                           (replay.Data != null && index >= 0 && index < count ? "   round " + replay.Data.frames[index].state.round : "");
            playButton.Label.text = replay.Playing ? "Pause" : "Play";
            speedButton.Label.text = ReplayConnection.Speeds[replay.SpeedIndex] + "x";
            if (!scrubbing && count > 1) scrub.SetValue(index / (float)(count - 1), false);
        }

        void Update()
        {
            if (!IsOpen || replay == null) return;
            if (Input.GetKeyDown(KeyCode.Space)) replay.TogglePlay();
            if (Input.GetKeyDown(KeyCode.RightArrow)) replay.Step(1);
            if (Input.GetKeyDown(KeyCode.LeftArrow)) replay.Step(-1);
        }
    }

    /// <summary>Join a running match by its code (as a player in an open seat, or as a spectator), or
    /// resume the last match this client played in with its saved seat token.</summary>
    public class JoinScreen : UiScreen
    {
        public Action CloseClicked;
        public Action<MatchConfig> JoinClicked;
        InputField code;
        UiCycler seatCycler;
        UiButton resume;
        Text note;
        static readonly string[] SeatOptions = { "Spectate", "Seat 2", "Seat 3", "Seat 4", "Seat 5", "Seat 6" };

        protected override void OnBuild(RectTransform root)
        {
            var dim = UIKit.NewRect("Dim", root).Stretch();
            dim.gameObject.AddComponent<Image>().color = new Color(0.02f, 0.03f, 0.08f, 0.8f);
            var panel = UIKit.Panel(root, "Panel");
            panel.Place(UIKit.MC, UIKit.MC, Vector2.zero, new Vector2(1000f, 640f));
            var title = UIKit.AddText(panel, "Join a Quest", 56, Palette.Gold, TextAnchor.MiddleCenter, true).Shadow(3f);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -36f), new Vector2(800f, 80f));
            UIKit.Divider(panel, 520f, UIKit.TC, new Vector2(0f, -120f));

            Label(panel, "Match code", -170f);
            code = UIKit.TextInput(panel, "Code", "", "e.g. m12345-a1b2c3", new Vector2(520f, 64f));
            ((RectTransform)code.transform).Place(UIKit.TR, UIKit.TR, new Vector2(-60f, -160f), new Vector2(520f, 64f));
            Label(panel, "Take", -260f);
            seatCycler = UIKit.Cycler(panel, "Seat", SeatOptions, 0, i => { }, new Vector2(520f, 64f));
            ((RectTransform)seatCycler.transform).Place(UIKit.TR, UIKit.TR, new Vector2(-60f, -250f), new Vector2(520f, 64f));
            note = UIKit.AddText(panel, "The host finds the code in the Seats panel. A seat can be joined if the host set it to \"Friend\".",
                                 24, Palette.Dim, TextAnchor.UpperLeft, false).Shadow(1.2f);
            note.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(60f, -340f), new Vector2(880f, 80f));

            var cancel = UIKit.Button(panel, "Cancel", "Cancel", () => { if (CloseClicked != null) CloseClicked(); }, false, 30);
            ((RectTransform)cancel.transform).Place(UIKit.BL, UIKit.BL, new Vector2(50f, 40f), new Vector2(260f, 84f));
            resume = UIKit.Button(panel, "Resume", "Resume last", Resume, false, 28, "dice");
            ((RectTransform)resume.transform).Place(UIKit.BC, UIKit.BC, new Vector2(0f, 40f), new Vector2(300f, 84f));
            var join = UIKit.Button(panel, "Join", "Join", Join, true, 34, "play");
            ((RectTransform)join.transform).Place(UIKit.BR, UIKit.BR, new Vector2(-50f, 40f), new Vector2(260f, 84f));
        }

        void Label(Transform parent, string text, float y)
        {
            var t = UIKit.AddText(parent, text, 32, Palette.Cream, TextAnchor.MiddleLeft, true).Shadow();
            t.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(60f, y + 10f), new Vector2(320f, 64f));
        }

        protected override void OnOpen()
        {
            resume.gameObject.SetActive(!string.IsNullOrEmpty(UserSettings.LastMatchId));
            if (string.IsNullOrEmpty(code.text)) code.text = "";
        }

        void Join()
        {
            string id = (code.text ?? "").Trim();
            if (id.Length == 0) { note.text = "Enter the match code first."; note.color = Palette.Danger; return; }
            var cfg = new MatchConfig { join_match_id = id, join_seat = seatCycler.Index == 0 ? -1 : seatCycler.Index };
            if (JoinClicked != null) JoinClicked(cfg);
        }

        void Resume()
        {
            var cfg = new MatchConfig { join_match_id = UserSettings.LastMatchId, join_token = UserSettings.LastToken };
            if (JoinClicked != null) JoinClicked(cfg);
        }

        public override bool OnEscape()
        {
            if (CloseClicked != null) CloseClicked();
            return true;
        }
    }

    /// <summary>Matchmaking: choose how many seats you want; the server groups waiting players into a match
    /// (on the least busy game server) and, if nobody else comes, fills the empty seats with computer players.</summary>
    public class MatchmakingScreen : UiScreen
    {
        public Action CloseClicked;
        public Action<MatchConfig> SearchClicked;
        UiCycler players, fill;
        static readonly string[] PlayerOptions = { "2 players", "3 players", "4 players", "5 players", "6 players" };
        static readonly string[] FillOptions = { "after 10 s", "after 20 s", "after 45 s", "never (people only)" };
        static readonly float[] FillSeconds = { 10f, 20f, 45f, 0f };

        protected override void OnBuild(RectTransform root)
        {
            var dim = UIKit.NewRect("Dim", root).Stretch();
            dim.gameObject.AddComponent<Image>().color = new Color(0.02f, 0.03f, 0.08f, 0.8f);
            var panel = UIKit.Panel(root, "Panel");
            panel.Place(UIKit.MC, UIKit.MC, Vector2.zero, new Vector2(1000f, 600f));
            var title = UIKit.AddText(panel, "Find a Match", 56, Palette.Gold, TextAnchor.MiddleCenter, true).Shadow(3f);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -36f), new Vector2(800f, 80f));
            UIKit.Divider(panel, 520f, UIKit.TC, new Vector2(0f, -120f));

            Label(panel, "Match size", -170f);
            players = UIKit.Cycler(panel, "Players", PlayerOptions, 2, i => { }, new Vector2(520f, 64f));
            ((RectTransform)players.transform).Place(UIKit.TR, UIKit.TR, new Vector2(-60f, -160f), new Vector2(520f, 64f));
            Label(panel, "Computer players", -260f);
            fill = UIKit.Cycler(panel, "Fill", FillOptions, 1, i => { }, new Vector2(520f, 64f));
            ((RectTransform)fill.transform).Place(UIKit.TR, UIKit.TR, new Vector2(-60f, -250f), new Vector2(520f, 64f));
            var note = UIKit.AddText(panel, "Other players searching for the same size are seated with you. Uses the default map and rules.",
                                     24, Palette.Dim, TextAnchor.UpperLeft, false).Shadow(1.2f);
            note.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(60f, -340f), new Vector2(880f, 80f));

            var cancel = UIKit.Button(panel, "Cancel", "Cancel", () => { if (CloseClicked != null) CloseClicked(); }, false, 30);
            ((RectTransform)cancel.transform).Place(UIKit.BL, UIKit.BL, new Vector2(50f, 40f), new Vector2(260f, 84f));
            var go = UIKit.Button(panel, "Search", "Search", Search, true, 34, "play");
            ((RectTransform)go.transform).Place(UIKit.BR, UIKit.BR, new Vector2(-50f, 40f), new Vector2(260f, 84f));
        }

        void Label(Transform parent, string text, float y)
        {
            var t = UIKit.AddText(parent, text, 32, Palette.Cream, TextAnchor.MiddleLeft, true).Shadow();
            t.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(60f, y + 10f), new Vector2(360f, 64f));
        }

        void Search()
        {
            var cfg = new MatchConfig { queue = true, queue_players = players.Index + 2, queue_fill_after = FillSeconds[fill.Index] };
            if (SearchClicked != null) SearchClicked(cfg);
        }

        public override bool OnEscape()
        {
            if (CloseClicked != null) CloseClicked();
            return true;
        }
    }
}

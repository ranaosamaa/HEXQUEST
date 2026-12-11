using System;
using System.Collections;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.Networking;
using UnityEngine.UI;

namespace HexQuest
{
    /// <summary>
    /// Owns the whole application: world, UI, menus, lobby, match lifecycle, joining, replays, the agent
    /// inspector, pause, game over, settings, transitions and the server connection choice. Built in code.
    /// </summary>
    public class AppFlow : MonoBehaviour
    {
        [Serializable] class LlmInfo { public bool configured; public string model; }
        [Serializable] class Health { public bool ok; public string rules_version; public LlmInfo llm; }

        Camera cam;
        CameraController camCtrl;
        GameObject worldRoot, vignette;
        HexGridView grid;
        FxManager fx;
        HudController hud;
        GameController controller;
        CanvasScaler scaler, overlayScaler, hudScaler, backdropScaler;
        static readonly Vector2 DesignSize = new Vector2(1920f, 1080f);   // every screen is laid out in this area
        Image fader;
        Text toast;
        TitleBackground bg;
        MainMenuScreen menu;
        LobbyScreen lobby;
        SettingsScreen settings;
        HowToScreen howTo;
        AgentsScreen agentsInfo;
        PauseScreen pause;
        GameOverScreen gameOver;
        DialogScreen dialog;
        InspectorScreen inspector;
        ReplayListScreen replayList;
        ReplayBarScreen replayBar;
        JoinScreen join;
        MatchmakingScreen find;

        readonly List<UiScreen> overlays = new List<UiScreen>();
        MockGameServer mock;
        LocalServerLauncher launcher;
        WebSocketGameConnection ws;
        ReplayConnection replayConn;
        ReplayPayload lastReplay;
        MatchConfig lastConfig;
        bool playing, replaying, busy;
        Coroutine toastRoutine;

        // =============================================================== boot

        public void Boot(Camera camera)
        {
            cam = camera;
            AudioManager.Create();
            UserSettings.ApplyGraphics();
            UserSettings.ApplyDisplay();

            cam.orthographic = true;
            cam.clearFlags = CameraClearFlags.SolidColor;
            cam.backgroundColor = Palette.Water;
            cam.transform.position = new Vector3(0f, 0f, -10f);
            camCtrl = cam.GetComponent<CameraController>();
            if (camCtrl == null) camCtrl = cam.gameObject.AddComponent<CameraController>();
            camCtrl.InputEnabled = false;

            // ---- world (hidden until a match starts)
            worldRoot = new GameObject("World");
            new GameObject("Water").AddComponent<WaterView>().transform.SetParent(worldRoot.transform, false);
            grid = new GameObject("HexGrid").AddComponent<HexGridView>();
            grid.transform.SetParent(worldRoot.transform, false);
            fx = new GameObject("Effects").AddComponent<FxManager>();
            fx.transform.SetParent(worldRoot.transform, false);
            fx.Init(UIKit.Font);
            worldRoot.SetActive(false);

            // ---- UI
            if (FindAnyObjectByType<EventSystem>() == null)
                new GameObject("EventSystem", typeof(EventSystem), typeof(StandaloneInputModule));
            BuildUi();
            UserSettings.Changed += ApplyUiScale;
            ApplyUiScale();

            controller = gameObject.AddComponent<GameController>();
            controller.Init(grid, hud, camCtrl, cam, fx);
            controller.MatchFinished += s => StartCoroutine(ShowGameOver(s));
            controller.ConnectionProblem += OnConnectionProblem;
            controller.PauseRequested += OpenPause;
            controller.InspectorRequested += OpenInspector;
            hud.MenuClicked += OpenPause;

            // Standalone game: start the bundled server (when it is present and nothing is running yet).
            launcher = gameObject.AddComponent<LocalServerLauncher>();
            launcher.EnsureServer(UserSettings.ServerUrl);

            StartCoroutine(Transition(() => ShowMainMenuNow(), true));

            // HexQuest.exe -screenshots <folder>: tour the screens, save a picture of each, quit (README images)
            var args = Environment.GetCommandLineArgs();
            int k = Array.IndexOf(args, "-screenshots");
            if (k >= 0 && k + 1 < args.Length) StartCoroutine(ScreenshotTour(args[k + 1]));
        }

        // =============================================================== screenshot tour (documentation)

        IEnumerator Shot(string dir, string name)
        {
            yield return new WaitForEndOfFrame();
            ScreenCapture.CaptureScreenshot(System.IO.Path.Combine(dir, name + ".png"));
            yield return null;
            yield return new WaitForSecondsRealtime(0.3f);
        }

        IEnumerator Wait(float seconds)
        {
            float end = Time.realtimeSinceStartup + seconds;
            while (Time.realtimeSinceStartup < end) yield return null;
        }

        IEnumerator ScreenshotTour(string dir)
        {
            System.IO.Directory.CreateDirectory(dir);
            UserSettings.UseMock = false;
            Screen.SetResolution(1600, 900, FullScreenMode.Windowed);
            yield return Wait(3f);
            while (launcher != null && launcher.Starting) yield return null;
            yield return Shot(dir, "01_main_menu");

            PushOverlay(agentsInfo);
            agentsInfo.ShowPage(3);
            yield return Wait(1f);
            yield return Shot(dir, "09_the_agents");
            agentsInfo.ShowPage(6);
            yield return Wait(0.6f);
            yield return Shot(dir, "10_style_coach");
            agentsInfo.Close(0f);
            yield return Wait(0.6f);

            Go(() => { menu.Close(0f); lobby.Open(); bg.SetDim(0.38f); });
            yield return Wait(5f);
            yield return Shot(dir, "02_lobby");

            Go(() => { lobby.Close(0f); menu.Open(); bg.SetDim(0f); });
            yield return Wait(1.2f);
            PushOverlay(find);
            yield return Wait(1.2f);
            yield return Shot(dir, "03_find_a_match");
            find.Close(0f);

            var cfg = new MatchConfig
            {
                player_count = 4, board_radius = 5, rounds = 40, map_seed = 4242, human_turn_seconds = 0f,
                agents = new List<string> { "planner", "adaptive", "learner" }, assistance = true,
            };
            Go(() => BeginMatch(cfg));
            var rng = new System.Random(7);
            bool battle = false;
            float until = Time.realtimeSinceStartup + 75f;
            while (Time.realtimeSinceStartup < until)
            {
                controller.AutoPlayOne(rng);
                if (!battle && hud.Dice.IsShowing && Time.realtimeSinceStartup > until - 60f)
                {
                    yield return Wait(1.1f);          // let the dice land
                    yield return Shot(dir, "05_battle");
                    battle = true;
                }
                yield return Wait(0.25f);
            }
            float give = Time.realtimeSinceStartup + 30f;          // a calm moment: our turn, captions faded
            while (!controller.IsMyTurn && Time.realtimeSinceStartup < give) yield return null;
            yield return Wait(2.4f);
            yield return Shot(dir, "04_match");

            OpenInspector();
            yield return Wait(2f);
            yield return Shot(dir, "06_agent_inspector");
            CloseInspector();

            Go(() => ShowReplayListNow());
            yield return Wait(4f);
            yield return Shot(dir, "07_chronicles");

            PushOverlay(howTo);
            yield return Wait(1f);
            howTo.AskOnLastPage("What happens if my attack fails?");
            yield return Wait(3f);
            yield return Shot(dir, "08_ask_the_rulebook");
            yield return Wait(1f);
            Application.Quit();
        }

        CanvasScaler NewCanvas(string canvasName, int order, out Transform root)
        {
            var go = new GameObject(canvasName, typeof(Canvas), typeof(CanvasScaler), typeof(GraphicRaycaster));
            go.transform.SetParent(transform, false);
            var canvas = go.GetComponent<Canvas>();
            canvas.renderMode = RenderMode.ScreenSpaceOverlay;
            canvas.sortingOrder = order;
            var sc = go.GetComponent<CanvasScaler>();
            // Expand: the whole design area is scaled to fit inside the window, whatever its size or shape,
            // so nothing is pushed off-screen or onto its neighbours. Extra room on a wide or tall window goes
            // to the sides (or top and bottom); elements anchored to the edges follow them.
            sc.uiScaleMode = CanvasScaler.ScaleMode.ScaleWithScreenSize;
            sc.referenceResolution = DesignSize;
            sc.screenMatchMode = CanvasScaler.ScreenMatchMode.Expand;
            root = go.transform;
            return sc;
        }

        void BuildUi()
        {
            Transform ui, top, hudRoot, back;
            backdropScaler = NewCanvas("UI Backdrop", 5, out back);    // title art and vignette, behind everything
            hudScaler = NewCanvas("UI HUD", 8, out hudRoot);          // in-game HUD, under menus and dialogs
            scaler = NewCanvas("UI", 10, out ui);                     // menus, lobby, dialogs (always fit)
            overlayScaler = NewCanvas("UI Overlay", 50, out top);

            var vig = UIKit.NewRect("Vignette", back).Stretch();
            UIKit.Img(vig, "ui_vignette", new Color(1f, 1f, 1f, 0.8f), false);
            vignette = vig.gameObject;
            vignette.SetActive(false);

            bg = gameObject.AddComponent<TitleBackground>();
            bg.Build(back);
            hud = gameObject.AddComponent<HudController>();
            hud.Build(hudRoot);

            menu = Screen_<MainMenuScreen>(ui);
            lobby = Screen_<LobbyScreen>(ui);
            replayList = Screen_<ReplayListScreen>(ui);
            replayBar = Screen_<ReplayBarScreen>(ui);
            howTo = Screen_<HowToScreen>(ui);
            agentsInfo = Screen_<AgentsScreen>(ui);
            settings = Screen_<SettingsScreen>(ui);
            join = Screen_<JoinScreen>(ui);
            find = Screen_<MatchmakingScreen>(ui);
            inspector = Screen_<InspectorScreen>(ui);
            pause = Screen_<PauseScreen>(ui);
            gameOver = Screen_<GameOverScreen>(ui);
            dialog = Screen_<DialogScreen>(ui);

            menu.PlayClicked = () => Go(() => { menu.Close(0f); lobby.Open(); bg.SetDim(0.38f); });
            menu.JoinClicked = () =>
            {
                if (UserSettings.UseMock) { ShowToast("Joining a quest needs the game server - turn off offline mode in Settings."); return; }
                PushOverlay(join);
            };
            menu.FindClicked = () =>
            {
                if (UserSettings.UseMock) { ShowToast("Matchmaking needs the game server - turn off offline mode in Settings."); return; }
                PushOverlay(find);
            };
            menu.ReplaysClicked = () => Go(() => { menu.Close(0f); replayList.Open(); bg.SetDim(0.38f); });
            menu.HowToClicked = () => PushOverlay(howTo);
            menu.AgentsClicked = () => PushOverlay(agentsInfo);
            menu.SettingsClicked = () => PushOverlay(settings);
            menu.QuitClicked = Quit;

            lobby.BackClicked = () => Go(() => { lobby.Close(0f); menu.Open(); bg.SetDim(0f); });
            lobby.StartClicked = cfg => Go(() => { lobby.Close(0f); BeginMatch(cfg); });
            lobby.CheckServer = CheckServer;

            replayList.BackClicked = () => Go(() => { replayList.Close(0f); menu.Open(); bg.SetDim(0f); });
            replayList.FetchList = done => StartCoroutine(GetJson<MatchList>("/matches?limit=80", done));
            replayList.FetchHall = done => StartCoroutine(GetJson<HallOfFamePayload>("/halloffame", done));
            replayList.MatchChosen = LoadReplay;
            replayBar.ExitClicked = () => Go(() => { ShowReplayListNow(); });

            find.CloseClicked = () => find.Close();
            find.SearchClicked = cfg => { find.Close(0f); Go(() => BeginMatch(cfg)); };
            join.CloseClicked = () => join.Close();
            join.JoinClicked = cfg => { join.Close(0f); Go(() => BeginMatch(cfg)); };

            inspector.CloseClicked = CloseInspector;
            inspector.FetchCurve = done =>
            {
                if (UserSettings.UseMock) { done(null); return; }
                StartCoroutine(GetJson<CurvePayload>("/training/curve", (c, err) => done(c)));
            };

            howTo.CloseClicked = () => howTo.Close();
            agentsInfo.CloseClicked = () => agentsInfo.Close();
            howTo.AskRulebook = (q, done) =>
            {
                if (UserSettings.UseMock) { done(null, "offline mode"); return; }
                StartCoroutine(GetJson<RulebookAnswer>("/rules/ask?q=" + UnityWebRequest.EscapeURL(q), done));
            };
            settings.CloseClicked = () => settings.Close();

            pause.ResumeClicked = ClosePause;
            pause.SettingsClicked = () => PushOverlay(settings);
            pause.HowToClicked = () => PushOverlay(howTo);
            pause.RestartClicked = () =>
            {
                ClosePause();
                if (replaying) Go(() => BeginReplay(lastReplay));
                else if (lastConfig != null && lastConfig.IsJoin) ShowToast("Only the host can restart a shared quest.");
                else Go(() => BeginMatch(lastConfig));
            };
            pause.LobbyClicked = () => Go(() => { if (replaying) ShowReplayListNow(); else ShowLobbyNow(); });
            pause.MenuClicked = () => Go(() => { ShowMainMenuNow(); });

            gameOver.RematchClicked = () =>
            {
                if (lastConfig.IsJoin) { Go(() => ShowLobbyNow()); return; }
                lastConfig.map_seed = UnityEngine.Random.Range(1, 99999);
                Go(() => BeginMatch(lastConfig));
            };
            gameOver.LobbyClicked = () => Go(() => { ShowLobbyNow(); });
            gameOver.MenuClicked = () => Go(() => { ShowMainMenuNow(); });

            // screens remove themselves from the overlay stack when they close
            foreach (var s in new UiScreen[] { howTo, agentsInfo, settings, pause, gameOver, dialog, join, find, inspector })
            {
                var captured = s;
                s.Closed += () => overlays.Remove(captured);
            }

            var fr = UIKit.NewRect("Fader", top).Stretch();
            fader = fr.gameObject.AddComponent<Image>();
            fader.color = new Color(0.02f, 0.03f, 0.08f, 1f);
            toast = UIKit.AddText(top, "", 34, Palette.Cream, TextAnchor.MiddleCenter, true).Shadow(2.5f);
            toast.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -260f), new Vector2(1200f, 60f));
            toast.color = new Color(1f, 1f, 1f, 0f);
        }

        T Screen_<T>(Transform parent) where T : UiScreen
        {
            var s = gameObject.AddComponent<T>();
            s.Build(parent);
            return s;
        }

        void ApplyUiScale()
        {
            if (scaler == null) return;
            // 100% = the layout fills the window (as large as fits); below that everything gets smaller and the
            // extra space goes to the game world. Larger than 100% would push the layout past the window edges.
            var r = DesignSize / Mathf.Min(1f, UserSettings.UiScale);
            scaler.referenceResolution = r;
            overlayScaler.referenceResolution = r;
            hudScaler.referenceResolution = r;
            backdropScaler.referenceResolution = DesignSize;
        }

        // =============================================================== navigation

        IEnumerator Transition(Action middle, bool skipFadeOut = false)
        {
            busy = true;
            if (!skipFadeOut) yield return FadeTo(1f, 0.22f);
            middle();
            yield return FadeTo(0f, 0.38f);
            busy = false;
        }

        IEnumerator FadeTo(float alpha, float duration)
        {
            fader.raycastTarget = true;
            float from = fader.color.a, t = 0f;
            while (t < duration)
            {
                t += Time.unscaledDeltaTime;
                var c = fader.color; c.a = Mathf.Lerp(from, alpha, Mathf.Clamp01(t / duration)); fader.color = c;
                yield return null;
            }
            var f = fader.color; f.a = alpha; fader.color = f;
            fader.raycastTarget = alpha > 0.01f;
        }

        void Go(Action middle)
        {
            if (busy) return;
            StartCoroutine(Transition(middle));
        }

        void CloseAllOverlays()
        {
            foreach (var s in new List<UiScreen>(overlays)) s.Close(0f);
            overlays.Clear();
        }

        void ShowMainMenuNow()
        {
            LeaveMatchState();
            lobby.Close(0f);
            replayList.Close(0f);
            menu.Open();
            bg.SetDim(0f);
        }

        void ShowLobbyNow()
        {
            LeaveMatchState();
            menu.Close(0f);
            replayList.Close(0f);
            lobby.Open();
            bg.SetDim(0.38f);
        }

        void ShowReplayListNow()
        {
            LeaveMatchState();
            menu.Close(0f);
            lobby.Close(0f);
            replayList.Open();
            bg.SetDim(0.38f);
        }

        void LeaveMatchState()
        {
            CloseAllOverlays();
            controller.EndMatch();
            controller.ReplayMode = false;
            replayBar.Close(0f);
            playing = false;
            replaying = false;
            worldRoot.SetActive(false);
            vignette.SetActive(false);
            hud.Show(false);
            camCtrl.InputEnabled = false;
            bg.Show(true);
            AudioManager.PlayMusic("music_menu");
        }

        void EnterWorld()
        {
            CloseAllOverlays();
            menu.Close(0f);
            lobby.Close(0f);
            replayList.Close(0f);
            bg.Show(false);
            worldRoot.SetActive(true);
            vignette.SetActive(true);
            hud.Show(true);
            hud.SetInteractable(true);
            camCtrl.InputEnabled = true;
            controller.InputEnabled = true;
            playing = true;
            AudioManager.PlayMusic("music_game");
        }

        void BeginMatch(MatchConfig cfg)
        {
            if (launcher != null && launcher.Starting)
            {
                StartCoroutine(BeginWhenServerReady(cfg));     // the bundled server is still starting
                return;
            }
            replayBar.Close(0f);
            replaying = false;
            controller.ReplayMode = false;
            lastConfig = cfg;
            if (!cfg.IsJoin && !cfg.IsQueue) UserSettings.SaveMatchConfig(cfg);
            EnterWorld();
            controller.BeginMatch(PickConnection(cfg), cfg);
        }

        IEnumerator BeginWhenServerReady(MatchConfig cfg)
        {
            ShowToast("Starting the game server...");
            while (launcher.Starting) yield return null;
            BeginMatch(cfg);
        }

        IGameConnection PickConnection(MatchConfig cfg)
        {
            if (UserSettings.UseMock && !cfg.IsJoin && !cfg.IsQueue)
            {
                if (mock == null) mock = new GameObject("MockGameServer").AddComponent<MockGameServer>();
                return mock;
            }
            if (ws == null) ws = new GameObject("ServerConnection").AddComponent<WebSocketGameConnection>();
            ws.Url = UserSettings.ServerUrl;
            return ws;
        }

        // =============================================================== replays

        void LoadReplay(string matchId)
        {
            ShowToast("Loading the chronicle...");
            StartCoroutine(GetJson<ReplayPayload>("/matches/" + UnityWebRequest.EscapeURL(matchId) + "/replay", (p, err) =>
            {
                if (p == null || p.frames == null || p.frames.Count == 0) { ShowToast("Could not load that match: " + (err ?? "empty")); return; }
                Go(() => BeginReplay(p));
            }));
        }

        void BeginReplay(ReplayPayload payload)
        {
            lastReplay = payload;
            controller.EndMatch();
            EnterWorld();
            replaying = true;
            controller.ReplayMode = true;
            controller.InputEnabled = false;          // replays never send actions
            if (replayConn == null) replayConn = new GameObject("ReplayConnection").AddComponent<ReplayConnection>();
            replayConn.Load(payload);
            controller.BeginMatch(replayConn, new MatchConfig());
            replayBar.Open();
            replayBar.Bind(replayConn);
        }

        // =============================================================== overlays

        void PushOverlay(UiScreen s)
        {
            if (!overlays.Contains(s)) overlays.Add(s);
            s.Open();
        }

        void OpenPause()
        {
            if (!playing || pause.IsOpen || gameOver.IsOpen || busy) return;
            camCtrl.InputEnabled = false;
            controller.InputEnabled = false;
            PushOverlay(pause);
        }

        void ClosePause()
        {
            pause.Close();
            RestoreInput();
        }

        void RestoreInput()
        {
            if (!playing) return;
            camCtrl.InputEnabled = true;
            controller.InputEnabled = !replaying;
        }

        void OpenInspector()
        {
            if (!playing || inspector.IsOpen || busy) return;
            camCtrl.InputEnabled = false;
            controller.InputEnabled = false;
            PushOverlay(inspector);
            inspector.Present(controller.State, controller.Decisions);
        }

        void CloseInspector()
        {
            inspector.Close();
            RestoreInput();
        }

        IEnumerator ShowGameOver(StateMessage s)
        {
            float t = 0f;
            while (t < 1.6f) { t += Time.unscaledDeltaTime; yield return null; }
            if (!playing || replaying || s == null) yield break;
            camCtrl.InputEnabled = false;
            controller.InputEnabled = false;
            int me = controller.IsSpectator ? -1 : controller.LocalSeat;
            var ranking = new List<PlayerData>(s.players);
            ranking.Sort((a, b) => b.score.CompareTo(a.score));
            bool won = me >= 0 && ranking[0].player_id == me && (ranking.Count < 2 || ranking[1].score < ranking[0].score);
            AudioManager.PlaySfx(won ? "victory" : "defeat", 1f, 0f);
            gameOver.Present(s, me);
            PushOverlay(gameOver);
            UserSettings.ForgetMatch();                // nothing left to resume
        }

        void OnConnectionProblem(string message, bool hadState)
        {
            if (dialog.IsOpen || !playing) return;
            overlays.Add(dialog);
            if (lastConfig != null && lastConfig.IsJoin)
            {
                dialog.Present(hadState ? "Connection lost" : "Cannot join",
                    message + "\n\nCheck the match code and that the server is running.",
                    "Try Again", () => Go(() => BeginMatch(lastConfig)),
                    "Main Menu", () => Go(() => ShowMainMenuNow()));
                return;
            }
            dialog.Present(hadState ? "Connection lost" : "The server is silent",
                message + "\n\nStart the Python server, or play offline against built-in opponents.",
                "Play Offline", () => { UserSettings.UseMock = true; Go(() => BeginMatch(lastConfig)); },
                "Back to Lobby", () => Go(() => ShowLobbyNow()));
        }

        void ShowToast(string text)
        {
            if (toastRoutine != null) StopCoroutine(toastRoutine);
            toastRoutine = StartCoroutine(ToastRoutine(text));
        }

        IEnumerator ToastRoutine(string text)
        {
            toast.text = text;
            float t = 0f;
            while (t < 2.6f)
            {
                t += Time.unscaledDeltaTime;
                float a = t < 0.2f ? t / 0.2f : (t > 2.1f ? (2.6f - t) / 0.5f : 1f);
                toast.color = new Color(1f, 1f, 1f, Mathf.Clamp01(a));
                yield return null;
            }
            toast.color = new Color(1f, 1f, 1f, 0f);
        }

        void Update()
        {
            if (Input.GetKeyDown(KeyCode.F11))           // quick fullscreen switch (same as the Settings toggle)
            {
                UserSettings.Fullscreen = !UserSettings.Fullscreen;
                UserSettings.ApplyDisplay();
            }
            if (!Input.GetKeyDown(KeyCode.Escape) || busy) return;
            if (overlays.Count > 0) overlays[overlays.Count - 1].OnEscape();
            else if (playing) controller.HandleEscape();
            else if (lobby.IsOpen) lobby.OnEscape();
            else if (replayList.IsOpen) replayList.OnEscape();
        }

        // =============================================================== helpers

        public void CheckServer(Action<bool, string> done) { StartCoroutine(CheckServerRoutine(done)); }

        IEnumerator CheckServerRoutine(Action<bool, string> done)
        {
            if (launcher != null)
            {
                launcher.EnsureServer(UserSettings.ServerUrl);    // e.g. the address was changed back to local
                while (launcher.Starting) yield return null;      // the bundled server is still starting up
            }
            using (var req = UnityWebRequest.Get(HttpBase() + "/health"))
            {
                req.timeout = 4;
                yield return req.SendWebRequest();
                if (req.result == UnityWebRequest.Result.Success)
                {
                    var h = JsonUtility.FromJson<Health>(req.downloadHandler.text);
                    done(true, "Server online  -  rules v" + (h != null ? h.rules_version : "?"));
                    if (h != null && h.llm != null && lobby != null) lobby.SetCoachNote(h.llm.configured, h.llm.model);
                }
                else
                    done(false, "Server not reachable. Start it, or enable offline mode in Settings.");
            }
        }

        /// <summary>GET a JSON document from the game server (read-only endpoints).</summary>
        IEnumerator GetJson<T>(string path, Action<T, string> done) where T : class
        {
            using (var req = UnityWebRequest.Get(HttpBase() + path))
            {
                req.timeout = 20;
                yield return req.SendWebRequest();
                if (req.result != UnityWebRequest.Result.Success) { done(null, req.error); yield break; }
                T value = null;
                string error = null;
                try { value = JsonUtility.FromJson<T>(req.downloadHandler.text); }
                catch (Exception e) { error = e.Message; }
                done(value, error);
            }
        }

        static string HttpBase()
        {
            string u = UserSettings.ServerUrl.Trim();
            if (u.StartsWith("wss://")) u = "https://" + u.Substring(6);
            else if (u.StartsWith("ws://")) u = "http://" + u.Substring(5);
            if (u.EndsWith("/ws")) u = u.Substring(0, u.Length - 3);
            return u.TrimEnd('/');
        }

        void Quit()
        {
            Application.Quit();
#if UNITY_EDITOR
            UnityEditor.EditorApplication.isPlaying = false;
#endif
        }
    }
}

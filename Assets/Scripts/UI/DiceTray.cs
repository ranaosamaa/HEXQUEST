using System;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace HexQuest
{
    /// <summary>
    /// Dice tray for attacks. Purely cosmetic: the SERVER rolls the dice when it resolves the attack and
    /// sends every face in the RESULT; the tray only animates towards those faces.
    ///
    /// Human attack:  ShowReady (your dice vs the defender's, odds if the advisor is on) -> the player
    ///                presses Roll (or Space / Enter) -> BeginRoll, the dice tumble while the server
    ///                resolves -> Land with the real faces, totals and outcome.
    /// Agent attack:  Land directly: a short tumble, then the real faces.
    /// </summary>
    public class DiceTray : MonoBehaviour
    {
        enum Mode { Hidden, Ready, Rolling, Settled }

        sealed class Die
        {
            public RectTransform rt;
            public Image body;
            public Image[] pips = new Image[9];
            public Vector2 home;
        }

        // pip grid: index = row * 3 + col, row 0 at the top
        static readonly int[][] Faces =
        {
            new int[0], new[] { 4 }, new[] { 0, 8 }, new[] { 0, 4, 8 }, new[] { 0, 2, 6, 8 },
            new[] { 0, 2, 4, 6, 8 }, new[] { 0, 2, 3, 5, 6, 8 },
        };
        const int MaxDice = 9;
        const float DieSize = 68f, DieGap = 78f, MinTumble = 0.55f, ShowSettled = 1.7f;

        RectTransform root, panel;
        Text title, nameA, nameB, totalA, totalB, outcome, hint;
        UiButton rollButton, cancelButton;
        readonly List<Die> diceA = new List<Die>(), diceB = new List<Die>();
        Mode mode = Mode.Hidden;
        int countA, countB;
        float t, rollStart, nextFlip, hideAt;
        List<int> finalA, finalB;
        bool won;
        Action onRoll, onCancel, onSettled;
        System.Random rng = new System.Random();
        Color colA = Color.white, colB = Color.white;

        public bool AwaitingRoll { get { return mode == Mode.Ready; } }
        public bool IsShowing { get { return mode != Mode.Hidden; } }

        // ------------------------------------------------------------------ build

        public void Build(Transform parent)
        {
            root = UIKit.NewRect("DiceTray", parent).Stretch();
            panel = UIKit.Panel(root, "Panel");
            panel.Place(UIKit.MC, UIKit.MC, new Vector2(0f, 40f), new Vector2(1080f, 420f));

            title = UIKit.AddText(panel, "Battle!", 44, Palette.Gold, TextAnchor.MiddleCenter, true).Shadow(2.5f);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -18f), new Vector2(900f, 60f));

            nameA = Label(new Vector2(40f, -96f));
            nameB = Label(new Vector2(40f, -206f));
            totalA = Total(new Vector2(-40f, -96f));
            totalB = Total(new Vector2(-40f, -206f));
            for (int i = 0; i < MaxDice; i++)
            {
                diceA.Add(MakeDie(new Vector2(-232f + i * DieGap, 86f)));
                diceB.Add(MakeDie(new Vector2(-232f + i * DieGap, -24f)));
            }

            outcome = UIKit.AddText(panel, "", 40, Palette.Cream, TextAnchor.MiddleCenter, true).Shadow(2.5f);
            outcome.rectTransform.Place(UIKit.BC, UIKit.BC, new Vector2(0f, 96f), new Vector2(900f, 56f));
            hint = UIKit.AddText(panel, "", 24, Palette.Dim, TextAnchor.MiddleCenter, false).Shadow(1.5f);
            hint.rectTransform.Place(UIKit.BC, UIKit.BC, new Vector2(0f, 64f), new Vector2(900f, 34f));

            rollButton = UIKit.Button(panel, "Roll", "Roll!", () => Roll(), true, 38, "dice");
            ((RectTransform)rollButton.transform).Place(UIKit.BC, UIKit.BC, new Vector2(120f, 18f), new Vector2(300f, 86f));
            cancelButton = UIKit.Button(panel, "Cancel", "Cancel", Cancel, false, 28, "cancel");
            ((RectTransform)cancelButton.transform).Place(UIKit.BC, UIKit.BC, new Vector2(-170f, 22f), new Vector2(240f, 76f));

            root.gameObject.SetActive(false);
        }

        Text Label(Vector2 pos)
        {
            var t = UIKit.AddText(panel, "", 28, Palette.Cream, TextAnchor.MiddleLeft, true).Shadow(1.5f);
            t.rectTransform.Place(UIKit.TL, UIKit.TL, pos, new Vector2(230f, 70f));
            return t;
        }

        Text Total(Vector2 pos)
        {
            var t = UIKit.AddText(panel, "", 46, Palette.Gold, TextAnchor.MiddleRight, true).Shadow(2f);
            t.rectTransform.Place(UIKit.TR, UIKit.TR, pos, new Vector2(110f, 70f));
            return t;
        }

        Die MakeDie(Vector2 pos)
        {
            var d = new Die { home = pos };
            d.rt = UIKit.NewRect("Die", panel).Place(UIKit.MC, UIKit.MC, pos, new Vector2(DieSize, DieSize));
            d.body = d.rt.gameObject.AddComponent<Image>();
            d.body.sprite = ProceduralArt.RoundedRect();
            d.body.type = Image.Type.Sliced;
            d.body.raycastTarget = false;
            float off = DieSize * 0.28f, pip = DieSize * 0.19f;
            for (int k = 0; k < 9; k++)
            {
                int row = k / 3, col = k % 3;
                var p = UIKit.NewRect("Pip", d.rt).Place(UIKit.MC, UIKit.MC, new Vector2((col - 1) * off, (1 - row) * off), new Vector2(pip, pip));
                var img = p.gameObject.AddComponent<Image>();
                img.sprite = ProceduralArt.Circle();
                img.color = new Color(0.12f, 0.08f, 0.05f);
                img.raycastTarget = false;
                d.pips[k] = img;
            }
            return d;
        }

        // ------------------------------------------------------------------ public API

        public void ShowReady(string attacker, Color ca, int na, string defender, Color cb, int nb, string odds,
                              Action roll, Action cancel)
        {
            Setup(attacker, ca, na, defender, cb, nb);
            onRoll = roll; onCancel = cancel; onSettled = null;
            mode = Mode.Ready;
            title.text = "Attack " + defender + "?";
            outcome.text = na + " dice against " + nb + "  -  higher total wins, ties go to the defender";
            outcome.color = Palette.Cream;
            outcome.fontSize = 26;
            hint.text = string.IsNullOrEmpty(odds) ? "Press Roll (Space) to strike, Cancel (Esc) to back off" : odds;
            rollButton.gameObject.SetActive(true);
            cancelButton.gameObject.SetActive(true);
            for (int i = 0; i < na; i++) SetFace(diceA[i], 1 + rng.Next(6));
            for (int i = 0; i < nb; i++) SetFace(diceB[i], 1 + rng.Next(6));
        }

        /// <summary>The player pressed Roll: tumble until the server's result arrives.</summary>
        public void BeginRoll()
        {
            if (mode != Mode.Ready) return;
            StartTumble();
            hint.text = "The dice are cast...";
        }

        /// <summary>Show the server's dice for an attack (tumbling first if needed), then call settled.</summary>
        public void Land(ResultMessage r, string attacker, Color ca, string defender, Color cb, Action settled)
        {
            int na = r.dice_a != null && r.dice_a.Count > 0 ? r.dice_a.Count : 1;
            int nb = r.dice_b != null && r.dice_b.Count > 0 ? r.dice_b.Count : 1;
            if (mode != Mode.Rolling)
            {
                Setup(attacker, ca, na, defender, cb, nb);
                StartTumble();
                hint.text = "";
            }
            finalA = r.dice_a != null && r.dice_a.Count > 0 ? r.dice_a : new List<int> { Mathf.Clamp(r.roll_a, 1, 6) };
            finalB = r.dice_b != null && r.dice_b.Count > 0 ? r.dice_b : new List<int> { Mathf.Clamp(r.roll_b, 1, 6) };
            won = r.won;
            onSettled = settled;
            if (countA != finalA.Count || countB != finalB.Count) Setup(attacker, ca, finalA.Count, defender, cb, finalB.Count);
        }

        public void Cancel()
        {
            if (mode != Mode.Ready) return;
            var c = onCancel;
            Hide();
            if (c != null) c();
        }

        public void Hide()
        {
            mode = Mode.Hidden;
            onRoll = onCancel = onSettled = null;
            finalA = finalB = null;
            root.gameObject.SetActive(false);
        }

        // ------------------------------------------------------------------ internals

        void Roll()
        {
            if (mode != Mode.Ready) return;
            var r = onRoll;
            AudioManager.PlaySfx("ui_click", 0.9f);
            BeginRoll();
            if (r != null) r();
        }

        void Setup(string attacker, Color ca, int na, string defender, Color cb, int nb)
        {
            root.gameObject.SetActive(true);
            root.SetAsLastSibling();
            countA = Mathf.Clamp(na, 1, MaxDice);
            countB = Mathf.Clamp(nb, 1, MaxDice);
            colA = ca; colB = cb;
            nameA.text = "<color=#" + Palette.Hex(ca) + ">" + attacker + "</color>\n<size=20>attacks</size>";
            nameB.text = "<color=#" + Palette.Hex(cb) + ">" + defender + "</color>\n<size=20>defends</size>";
            totalA.text = totalB.text = "";
            Layout(diceA, countA, ca);
            Layout(diceB, countB, cb);
        }

        static void Layout(List<Die> dice, int count, Color c)
        {
            for (int i = 0; i < dice.Count; i++)
            {
                var d = dice[i];
                d.rt.gameObject.SetActive(i < count);
                d.rt.anchoredPosition = d.home;
                d.rt.localRotation = Quaternion.identity;
                d.rt.localScale = Vector3.one;
                d.body.color = Color.Lerp(Color.white, c, 0.22f);
            }
        }

        static void SetFace(Die d, int face)
        {
            face = Mathf.Clamp(face, 1, 6);
            for (int k = 0; k < 9; k++) d.pips[k].enabled = false;
            foreach (int k in Faces[face]) d.pips[k].enabled = true;
        }

        void StartTumble()
        {
            mode = Mode.Rolling;
            rollStart = t;
            nextFlip = 0f;
            finalA = finalB = null;
            rollButton.gameObject.SetActive(false);
            cancelButton.gameObject.SetActive(false);
            title.text = "Rolling...";
            outcome.text = "";
            outcome.fontSize = 40;
        }

        void Settle()
        {
            mode = Mode.Settled;
            hideAt = t + ShowSettled;
            int sa = 0, sb = 0;
            for (int i = 0; i < countA; i++) { SetFace(diceA[i], finalA[i]); sa += finalA[i]; }
            for (int i = 0; i < countB; i++) { SetFace(diceB[i], finalB[i]); sb += finalB[i]; }
            foreach (var d in diceA) { d.rt.anchoredPosition = d.home; d.rt.localRotation = Quaternion.identity; }
            foreach (var d in diceB) { d.rt.anchoredPosition = d.home; d.rt.localRotation = Quaternion.identity; }
            totalA.text = sa.ToString();
            totalB.text = sb.ToString();
            totalA.color = won ? Palette.Gold : Palette.Dim;
            totalB.color = won ? Palette.Dim : Palette.Gold;
            Fade(diceA, countA, won ? 1f : 0.55f, colA);
            Fade(diceB, countB, won ? 0.55f : 1f, colB);
            title.text = sa + "  vs  " + sb;
            outcome.text = won ? "Captured!" : (sa == sb ? "A tie - the defender holds" : "Repelled!");
            outcome.color = won ? Palette.Gold : Palette.Danger;
            hint.text = "";
            var cb = onSettled;
            onSettled = null;
            if (cb != null) cb();
        }

        static void Fade(List<Die> dice, int count, float a, Color c)
        {
            for (int i = 0; i < count; i++)
            {
                var col = Color.Lerp(Color.white, c, 0.22f);
                dice[i].body.color = new Color(col.r * a + (1f - a) * 0.35f, col.g * a + (1f - a) * 0.35f, col.b * a + (1f - a) * 0.35f, 1f);
                dice[i].rt.localScale = Vector3.one * (a >= 1f ? 1.12f : 0.92f);   // winners pop
            }
        }

        void Update()
        {
            t += Time.unscaledDeltaTime;
            switch (mode)
            {
                case Mode.Rolling:
                    if (t >= nextFlip)
                    {
                        nextFlip = t + 0.065f;
                        Tumble(diceA, countA);
                        Tumble(diceB, countB);
                    }
                    if (finalA != null && t - rollStart >= MinTumble) Settle();
                    else if (finalA == null && t - rollStart > 8f) Hide();   // result never came (e.g. connection lost)
                    break;
                case Mode.Settled:
                    float k = Mathf.Clamp01((hideAt - t) / 0.25f);
                    if (t >= hideAt) Hide();
                    else if (k < 1f) panel.localScale = Vector3.one * Mathf.Lerp(0.96f, 1f, k);
                    else panel.localScale = Vector3.one;
                    break;
                case Mode.Ready:
                    panel.localScale = Vector3.one;
                    if (Input.GetKeyDown(KeyCode.Space) || Input.GetKeyDown(KeyCode.Return)) Roll();
                    break;
            }
        }

        void Tumble(List<Die> dice, int count)
        {
            for (int i = 0; i < count; i++)
            {
                var d = dice[i];
                SetFace(d, 1 + rng.Next(6));
                d.rt.anchoredPosition = d.home + new Vector2(rng.Next(-7, 8), rng.Next(-9, 10));
                d.rt.localRotation = Quaternion.Euler(0f, 0f, rng.Next(-28, 29));
            }
        }
    }
}

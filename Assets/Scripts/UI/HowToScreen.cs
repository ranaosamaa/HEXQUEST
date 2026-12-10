using System;
using System.Text;
using UnityEngine;
using UnityEngine.UI;

namespace HexQuest
{
    /// <summary>
    /// Illustrated-by-text rules on parchment, paged. The last page, "Ask the Rulebook", sends a free-text
    /// question to the server (GET /rules/ask), which retrieves the matching rulebook passages and answers from
    /// them only, citing the sections it used.
    /// </summary>
    public class HowToScreen : UiScreen
    {
        public Action CloseClicked;
        public Action<string, Action<RulebookAnswer, string>> AskRulebook;     // set by AppFlow

        int page;
        Text title, body, pageText, answerText;
        UiButton prev, next;
        RectTransform askGroup;
        InputField askInput;
        int asked;

        static readonly string[] Titles = { "The Goal", "Your Turn", "The Six Deeds", "Battle and Fate", "Seeing the Map", "Ask the Rulebook" };
        static readonly string[] Bodies =
        {
            "Rule the map.\n\nAfter the final round the hero with the highest score wins.\n\n" +
            "Every hex you hold is worth 20 points. Every coin you keep is worth 1.\n\n" +
            "Ties go to the hero holding more land.",

            "Each round, every hero acts once, in seat order.\n\n" +
            "Choose a deed from the bar at the bottom (keys 1-6), then click one of the glowing hexes. " +
            "Gather and Upgrade happen at once. Press Space to pass.\n\n" +
            "Deeds that cannot be used right now are greyed out.",

            "Move - step your hero to a neighbouring hex.\n" +
            "Claim - pay coins to take a free hex touching your land.\n" +
            "Reinforce - add a soldier to one of your hexes.\n" +
            "Attack - strike an enemy hex next to a hex of yours holding two or more soldiers.\n" +
            "Gather - collect coins where your hero stands; deposits and upgrades add more.\n" +
            "Upgrade - pay coins to gather more every time.",

            "In an attack each soldier rolls a die and the totals are compared. The attacker needs the higher total; " +
            "ties favour the defender. A winner takes the hex and marches in.\n\n" +
            "Fate intervenes: deposits can surge or run dry, rockslides can close hexes for a few rounds, " +
            "and a hero may abandon the quest. None of it is announced in advance.",

            "Right-drag or WASD  -  pan the camera\n" +
            "Mouse wheel  -  zoom\n" +
            "Esc  -  cancel an action, or open the menu\n" +
            "Space  -  pass your turn\n\n" +
            "A shield on a hex shows its soldiers. A gold coin shows a deposit. " +
            "A coloured glow shows who owns the land.",

            "",
        };

        bool OnAskPage { get { return page == Titles.Length - 1; } }

        protected override void OnBuild(RectTransform root)
        {
            var dim = UIKit.NewRect("Dim", root).Stretch();
            dim.gameObject.AddComponent<Image>().color = new Color(0.02f, 0.03f, 0.08f, 0.78f);

            var panel = UIKit.Panel(root, "Parchment", "ui_panel_parchment");
            panel.Place(UIKit.MC, UIKit.MC, Vector2.zero, new Vector2(1240f, 800f));
            title = UIKit.AddText(panel, "", 58, Palette.Ink, TextAnchor.MiddleCenter, true);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -60f), new Vector2(1000f, 80f));
            UIKit.Divider(panel, 640f, UIKit.TC, new Vector2(0f, -150f)).GetComponent<Image>().color = Palette.GoldDark;
            body = UIKit.AddText(panel, "", 36, Palette.Ink, TextAnchor.UpperLeft, false);
            body.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(110f, -185f), new Vector2(1020f, 440f));

            // "Ask the Rulebook" page
            askGroup = UIKit.NewRect("Ask", panel).Place(UIKit.TL, UIKit.TL, new Vector2(110f, -180f), new Vector2(1020f, 450f));
            askInput = UIKit.TextInput(askGroup, "Question", "", "e.g. how much does a claim cost?", new Vector2(760f, 72f));
            ((RectTransform)askInput.transform).Place(UIKit.TL, UIKit.TL, Vector2.zero, new Vector2(760f, 72f));
            askInput.characterLimit = 200;
            askInput.onEndEdit.AddListener(_ => { if (Input.GetKey(KeyCode.Return) || Input.GetKey(KeyCode.KeypadEnter)) Ask(); });
            var askButton = UIKit.Button(askGroup, "AskButton", "Ask", Ask, true, 30, "book");
            ((RectTransform)askButton.transform).Place(UIKit.TR, UIKit.TR, Vector2.zero, new Vector2(230f, 72f));
            answerText = UIKit.AddText(askGroup, "", 30, Palette.Ink, TextAnchor.UpperLeft, false);
            answerText.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(0f, -100f), new Vector2(1020f, 350f));
            answerText.verticalOverflow = VerticalWrapMode.Truncate;

            prev = UIKit.Button(panel, "Prev", "Back", () => Go(-1), false, 30);
            ((RectTransform)prev.transform).Place(UIKit.BL, UIKit.BL, new Vector2(80f, 60f), new Vector2(240f, 80f));
            next = UIKit.Button(panel, "Next", "Next", () => Go(1), true, 30);
            ((RectTransform)next.transform).Place(UIKit.BR, UIKit.BR, new Vector2(-80f, 60f), new Vector2(240f, 80f));
            // Close leaves the rules from any page (Esc does the same)
            var close = UIKit.Button(panel, "Close", "Close", () => { if (CloseClicked != null) CloseClicked(); }, false, 30);
            ((RectTransform)close.transform).Place(UIKit.BC, UIKit.BC, new Vector2(0f, 60f), new Vector2(240f, 80f));
            pageText = UIKit.AddText(panel, "", 28, Palette.Ink, TextAnchor.MiddleRight, false);
            pageText.rectTransform.Place(UIKit.TR, UIKit.TR, new Vector2(-60f, -60f), new Vector2(110f, 50f));
        }

        void Go(int d)
        {
            page += d;
            if (page >= Titles.Length) { if (CloseClicked != null) CloseClicked(); return; }
            page = Mathf.Max(0, page);
            Show();
        }

        void Show()
        {
            title.text = Titles[page];
            body.text = Bodies[page];
            body.gameObject.SetActive(!OnAskPage);
            askGroup.gameObject.SetActive(OnAskPage);
            if (OnAskPage && string.IsNullOrEmpty(answerText.text))
                answerText.text = "Type a question about the rules and press Ask.\n\n" +
                                  "The answer is taken only from the rulebook, and the sections it came from are shown below it.";
            pageText.text = (page + 1) + " / " + Titles.Length;
            prev.Interactable = page > 0;
            ((Text)next.Label).text = page == Titles.Length - 1 ? "Done" : "Next";
        }

        void Ask()
        {
            string q = askInput.text.Trim();
            if (q.Length == 0) return;
            if (AskRulebook == null) { answerText.text = "The rulebook needs the game server."; return; }
            int ticket = ++asked;
            answerText.text = "Searching the rulebook...";
            AskRulebook(q, (a, err) =>
            {
                if (ticket != asked || answerText == null) return;          // a newer question was asked meanwhile
                if (a == null)
                {
                    answerText.text = "The rulebook could not be reached" +
                                      (string.IsNullOrEmpty(err) ? "." : " (" + err + ").") +
                                      "\nAsking needs the game server; offline practice has the pages before this one.";
                    return;
                }
                var sb = new StringBuilder(a.answer);
                if (a.sources != null && a.sources.Count > 0)
                {
                    sb.Append("\n\n<color=#6B5333><i>From: ");
                    for (int i = 0; i < a.sources.Count; i++) sb.Append(i > 0 ? ", " : "").Append(a.sources[i].section);
                    sb.Append("</i></color>");
                }
                answerText.text = sb.ToString();
            });
        }

        /// <summary>Jump to "Ask the Rulebook" and ask (used by the screenshot tour).</summary>
        public void AskOnLastPage(string question)
        {
            page = Titles.Length - 1;
            Show();
            askInput.text = question;
            Ask();
        }

        protected override void OnOpen() { page = 0; Show(); }

        public override bool OnEscape() { if (CloseClicked != null) CloseClicked(); return true; }
    }
}

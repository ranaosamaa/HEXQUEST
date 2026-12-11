using System;
using UnityEngine;
using UnityEngine.UI;

namespace HexQuest
{
    /// <summary>
    /// Main menu "The Agents": how each computer player plays, one page per agent, and how the style coach
    /// changes an agent's style during a match. Text only, so it works offline as well.
    /// </summary>
    public class AgentsScreen : UiScreen
    {
        public Action CloseClicked;

        int page;
        Text title, kind, body, pageText;
        UiButton prev, next;

        static readonly string[] Titles = { "The Opponents", "Wanderer", "Warlord", "Strategist", "Tactician", "Oracle", "Changing Style" };
        static readonly string[] Kinds =
        {
            "Five computer players, five ways to decide",
            "Easy  -  random baseline",
            "Normal  -  utility-based agent",
            "Hard  -  goal-based planning agent",
            "Adaptive  -  BDI agent (beliefs, desires, intentions)",
            "Learned  -  learning agent",
            "The style coach",
        };
        static readonly string[] Bodies =
        {
            "Every computer player sees exactly what you see: the board, the coins and the allowed moves. " +
            "None of them can peek at future dice or surprise events, and each must decide within a time limit.\n\n" +
            "Wanderer plays at random. Warlord grabs the best immediate gain. Strategist imagines the next rounds " +
            "before every move. Tactician reads its rivals and commits to a plan. Oracle plays with judgement " +
            "learned from thousands of practice games.\n\n" +
            "In the lobby you choose the style each seat starts with.",

            "Picks any allowed move at random, with no plan and no memory.\n\n" +
            "It is the yardstick every other agent must beat, and a gentle first opponent. " +
            "It always plays this way: the style coach never changes the Wanderer.",

            "Before every move it tries each allowed move one step ahead and scores the board that would result, " +
            "then plays the best one.\n\n" +
            "The score weighs land, coins, soldiers, income, land it could still claim and borders that are " +
            "exposed to stronger neighbours. Attacks are judged by rolling the dice several times in its head.\n\n" +
            "Fast and solid, but it never looks further than its own move.",

            "Shortlists its 8 most promising moves. For each one it plays out about 100 possible futures, five " +
            "rounds deep, with every hero moving plausibly, and keeps the move whose futures end best.\n\n" +
            "It sees consequences several rounds ahead: an attack that will be answered, a claim that pays off " +
            "later. That makes it strong, especially in a close endgame, and the slowest to decide.",

            "Watches what each rival does: who claims land, who attacks it, who gathers. From that it decides what " +
            "it wants most - defend, strike back, expand, move to richer ground or seize abandoned land - and " +
            "commits to it for a few turns.\n\n" +
            "If it is attacked or the map changes, it rethinks at once. The plan changes what it values, " +
            "then it picks the best move like the Warlord.",

            "Thinks like the Warlord, one move ahead, but its sense of what makes a position good was learned " +
            "from thousands of practice games against itself and the other agents.\n\n" +
            "It learned to value land it actually holds over coins and land it might claim one day. " +
            "During a match it no longer learns: its judgement is fixed, so its play is repeatable.",

            "With the style coach on (lobby, Coach), each thinking agent can switch to another agent's style " +
            "during the match: Warlord, Strategist, Tactician or Oracle.\n\n" +
            "Every 4 rounds, or sooner when it is losing land, the agent asks its coach. The LLM coach describes the " +
            "board to a language model, which picks a style and gives a reason. The rule coach decides by fixed " +
            "rules, and also stands in when the LLM cannot be reached.\n\n" +
            "Each change appears in the feed as STYLE, and the Agent Inspector shows the current style and why.",
        };

        protected override void OnBuild(RectTransform root)
        {
            var dim = UIKit.NewRect("Dim", root).Stretch();
            dim.gameObject.AddComponent<Image>().color = new Color(0.02f, 0.03f, 0.08f, 0.78f);

            var panel = UIKit.Panel(root, "Parchment", "ui_panel_parchment");
            panel.Place(UIKit.MC, UIKit.MC, Vector2.zero, new Vector2(1240f, 860f));
            title = UIKit.AddText(panel, "", 58, Palette.Ink, TextAnchor.MiddleCenter, true);
            title.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -56f), new Vector2(1000f, 80f));
            kind = UIKit.AddText(panel, "", 30, Palette.GoldDark, TextAnchor.MiddleCenter, true);
            kind.rectTransform.Place(UIKit.TC, UIKit.TC, new Vector2(0f, -132f), new Vector2(1040f, 46f));
            UIKit.Divider(panel, 640f, UIKit.TC, new Vector2(0f, -186f)).GetComponent<Image>().color = Palette.GoldDark;
            body = UIKit.AddText(panel, "", 31, Palette.Ink, TextAnchor.UpperLeft, false);
            body.rectTransform.Place(UIKit.TL, UIKit.TL, new Vector2(110f, -214f), new Vector2(1020f, 480f));
            body.verticalOverflow = VerticalWrapMode.Truncate;

            prev = UIKit.Button(panel, "Prev", "Back", () => Go(-1), false, 30);
            ((RectTransform)prev.transform).Place(UIKit.BL, UIKit.BL, new Vector2(80f, 56f), new Vector2(240f, 80f));
            next = UIKit.Button(panel, "Next", "Next", () => Go(1), true, 30);
            ((RectTransform)next.transform).Place(UIKit.BR, UIKit.BR, new Vector2(-80f, 56f), new Vector2(240f, 80f));
            var close = UIKit.Button(panel, "Close", "Close", () => { if (CloseClicked != null) CloseClicked(); }, false, 30);
            ((RectTransform)close.transform).Place(UIKit.BC, UIKit.BC, new Vector2(0f, 56f), new Vector2(240f, 80f));
            pageText = UIKit.AddText(panel, "", 28, Palette.Ink, TextAnchor.MiddleRight, false);
            pageText.rectTransform.Place(UIKit.TR, UIKit.TR, new Vector2(-60f, -56f), new Vector2(110f, 50f));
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
            kind.text = Kinds[page];
            body.text = Bodies[page];
            pageText.text = (page + 1) + " / " + Titles.Length;
            prev.Interactable = page > 0;
            ((Text)next.Label).text = page == Titles.Length - 1 ? "Done" : "Next";
        }

        /// <summary>Open on a given page (used by the screenshot tour).</summary>
        public void ShowPage(int p) { page = Mathf.Clamp(p, 0, Titles.Length - 1); Show(); }

        protected override void OnOpen() { page = 0; Show(); }

        public override bool OnEscape() { if (CloseClicked != null) CloseClicked(); return true; }
    }
}

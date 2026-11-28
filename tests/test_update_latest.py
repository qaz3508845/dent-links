"""Offline tests for scripts/update_latest.py. Run: python3 -m unittest discover -s tests"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import update_latest as ul  # noqa: E402


class UpdateLatestTests(unittest.TestCase):
    def test_live_index_has_markers(self):
        vid, title = ul.read_current((ROOT / "index.html").read_text(encoding="utf-8"))
        self.assertRegex(vid, r"^[A-Za-z0-9_-]{11}$")
        self.assertTrue(title)

    def test_apply_update_round_trips_and_is_idempotent(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        once = ul.apply_update(html, "AAAAAAAAAAA", "新標題 <b>&")
        self.assertEqual(ul.read_current(once), ("AAAAAAAAAAA", "新標題 <b>&"))
        self.assertIn("新標題 &lt;b&gt;&amp;", once)
        self.assertEqual(ul.apply_update(once, "AAAAAAAAAAA", "新標題 <b>&"), once)
        # Everything outside the marked block is untouched.
        start = html.index("<!-- LATEST_VIDEO_START")
        self.assertEqual(once[:start], html[:start])

    def test_title_with_backslash_is_literal(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        out = ul.apply_update(html, "BBBBBBBBBBB", r"C:\new \1 \g<0>")
        self.assertEqual(ul.read_current(out)[1], r"C:\new \1 \g<0>")

    def test_display_title_strips_series_tags(self):
        self.assertEqual(ul.display_title("AI 記憶（下）｜Claude 怎麼記住你"), "AI 記憶（下）")
        # A part carrying a series tag (【…】/AI懶人包/Vibe Coding) is not used as the card title.
        self.assertEqual(ul.display_title("【AI懶人包】AI 記憶（下）｜Claude 怎麼記住你"), "Claude 怎麼記住你")
        self.assertEqual(ul.display_title(""), "")

    def test_channel_page_skips_upcoming(self):
        data = {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
            "selected": True, "content": {"x": [
                {"videoRenderer": {"videoId": "UPCOMING001", "title": {"simpleText": "s"},
                                   "upcomingEventData": {}}},
                {"videoRenderer": {"videoId": "PUBLIC00001", "title": {"simpleText": "p"}}},
            ]}}}]}}}
        html = "var ytInitialData = " + json.dumps(data) + ";"
        ids = [i["vid"] if isinstance(i, dict) and "vid" in i else i for i in ul.parse_channel_page(html)]
        self.assertEqual(len(ids), 1)
        self.assertIn("PUBLIC00001", json.dumps(ids))


if __name__ == "__main__":
    unittest.main()

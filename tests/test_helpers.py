"""Unit tests for helper modules (generate_film_comments, long_film_map, fetch_long_videos)."""

import unittest
from random import Random

import fetch_long_videos
import generate_film_comments as gfc
import long_film_map


class HelperModuleTests(unittest.TestCase):
    def test_parse_iso_duration(self):
        self.assertEqual(fetch_long_videos.parse_iso_duration("PT15M30S"), 930)
        self.assertEqual(fetch_long_videos.parse_iso_duration("PT1H2M3S"), 3723)
        self.assertEqual(fetch_long_videos.parse_iso_duration("P1DT1H"), 90000)
        self.assertEqual(fetch_long_videos.parse_iso_duration(""), 0)
        self.assertEqual(fetch_long_videos.parse_iso_duration("invalid"), 0)

    def test_extract_hook_filters_bullets_and_extracts_clean_sentence(self):
        bullet_caption = "Title\n\n· Fact one.\n· Fact two.\n· Fact three."
        self.assertEqual(gfc.extract_hook(bullet_caption), "")

        prose_caption = (
            "Short Title\n\n"
            "W 1939 roku wydarzyła się historia, o której wciąż mało kto pamięta. Drugie zdanie."
        )
        self.assertEqual(
            gfc.extract_hook(prose_caption),
            "W 1939 roku wydarzyła się historia, o której wciąż mało kto pamięta.",
        )

    def test_topic_label_zloto_fixed(self):
        self.assertEqual(gfc.topic_label("zloto"), "historia złota")

    def test_deterministic_comment_rng(self):
        video = {"id": 42, "caption": "Title\n\nBardzo ciekawa historia o tym, jak wszystko się zaczęło dawno temu."}
        c1 = gfc.build_comment(Random("42_fb"), video, "https://fb.example/1", "long_fb", "Iranu", "Iranie")
        c2 = gfc.build_comment(Random("42_fb"), video, "https://fb.example/1", "long_fb", "Iranu", "Iranie")
        self.assertEqual(c1, c2)

    def test_long_film_map_fb_never_falls_back_to_yt(self):
        # wojna1948 has YT link only, no FB link
        url_fb, kind_fb, gen_fb, loc_fb = long_film_map.get_long_film_link("wojna1948", 1, platform="fb")
        self.assertIsNone(url_fb)
        self.assertIsNone(kind_fb)
        self.assertTrue(gen_fb)
        self.assertTrue(loc_fb)

        url_yt, kind_yt, _, _ = long_film_map.get_long_film_link("wojna1948", 3, platform="yt")
        self.assertTrue(url_yt.startswith("https://www.youtube.com/"))
        self.assertEqual(kind_yt, "long_yt")


if __name__ == "__main__":
    unittest.main()

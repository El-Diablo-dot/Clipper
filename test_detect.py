r"""Run with: .venv\Scripts\python.exe -m unittest -v test_detect"""

import contextlib
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import cv2
import detect


class PhraseTests(unittest.TestCase):
    def test_case_whitespace_and_punctuation(self):
        for text in ["ELIMINATED BY: Player", "  eliminated\n\tBY : Player", "Eliminated\u00a0by"]:
            self.assertEqual(detect.classify_phrase(text), "eliminated_by")
        for text in ["ELIMINATED SELF", " eliminated\n SELF ", "ElImInAtEd\tSeLf"]:
            self.assertEqual(detect.classify_phrase(text), "self_elimination")

    def test_no_fuzzy_or_substring_matches(self):
        for text in ["", "RESPAWN AVAILABLE", "ELIMINATED", "ELIMINATED MYSELF",
                     "ELIMINATED BYSTANDER", "ELIMINATEDBY", "ELIMINATED BV", "WINNERS"]:
            self.assertIsNone(detect.classify_phrase(text), text)

    def test_player_name_does_not_replace_prefix_label(self):
        self.assertEqual(detect.classify_phrase("ELIMINATED BY: Eliminated Self"), "eliminated_by")

    def test_variants_of_one_frame_are_only_one_vote(self):
        class Capture:
            def isOpened(self): return True
            def get(self, key): return 10 if key == cv2.CAP_PROP_FPS else 100
            def set(self, *args): return True
            def read(self): return True, np.zeros((100, 100, 3), dtype=np.uint8)
            def release(self): pass

        texts = ["ELIMINATED SELF"] * 3 + [""] * 12
        with patch.object(cv2, "VideoCapture", return_value=Capture()), patch.object(detect, "ocr_images", return_value=texts):
            label, _ = detect.verify_banner(Path("fake.mp4"), 2, [.2, .94, .8, .99], .6)
            self.assertIsNone(label)
            texts[3:6] = ["eliminated\n self"] * 3
            label, _ = detect.verify_banner(Path("fake.mp4"), 2, [.2, .94, .8, .99], .6)
            self.assertEqual(label, "self_elimination")


class EventTests(unittest.TestCase):
    def run_signal(self, method, label):
        black = np.zeros((100, 100, 3), dtype=np.uint8)
        red = cv2.cvtColor(np.full_like(black, (172, 230, 190)), cv2.COLOR_HSV2BGR)
        strip = black.copy()
        strip[96:99, 35:65] = red[96:99, 35:65]
        # A banner, a brief dropout, a transition, and lingering respawn strip.
        signal = [black] * 4 + [strip] * 4 + [black] + [strip] * 3 + [red] * 4 + [strip] * 5 + [black] * 5
        output = io.StringIO()
        argv = ["detect.py", "detect", __file__, "--crop", ".35", ".96", ".65", ".99", "--method", method]
        with patch("sys.argv", argv), patch.object(detect, "samples", return_value=iter((i * .2, im) for i, im in enumerate(signal))), patch.object(detect, "verify_banner", return_value=(label, [])) as verify, contextlib.redirect_stdout(output):
            self.assertEqual(detect.main(), 0)
        return output.getvalue(), verify

    def test_phrase_onset_is_backdated_and_printed_once(self):
        output, verify = self.run_signal("phrases", "self_elimination")
        self.assertEqual(output.count("banner onset"), 1)
        self.assertIn("self_elimination", output)
        self.assertIn("(0.800s)", output)
        verify.assert_called_once()

    def test_rejected_color_candidate_is_not_retried_forever(self):
        output, verify = self.run_signal("phrases", None)
        self.assertNotIn("banner onset", output)
        verify.assert_called_once()

    def test_original_color_mode_does_not_call_ocr(self):
        output, verify = self.run_signal("color", None)
        self.assertEqual(output.count("banner onset"), 1)
        self.assertIn("color_candidate", output)
        verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()

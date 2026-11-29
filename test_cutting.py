"""Tests for event clipping without requiring real encoding or Windows OCR."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import cv2
import detect


class Capture:
    def isOpened(self): return True
    def get(self, key): return 10 if key == cv2.CAP_PROP_FPS else 200
    def release(self): pass


class CuttingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.video = self.root / "video with spaces.mp4"
        self.video.write_bytes(b"original recording")
        self.destination = self.root / "clips"

    def event(self, onset, label="eliminated_by", accepted=True):
        return {"onset_seconds": onset, "label": label, "accepted": accepted}

    def run_cut(self, events, encoder):
        with patch.object(cv2, "VideoCapture", return_value=Capture()), patch.object(detect.shutil, "which", return_value="ffmpeg"), patch.object(subprocess, "run", side_effect=encoder) as run, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = detect.cut_event_clips(self.video, events, self.destination)
        return status, run

    def encode(self, command, **kwargs):
        self.assertIsInstance(command, list)
        self.assertIn("-n", command)
        self.assertEqual(command[command.index("-i") + 1], str(self.video.resolve()))
        Path(command[-1]).write_bytes(b"encoded video")

    def test_timestamp_filename_carries_rounding(self):
        self.assertEqual(detect.clip_timestamp(751), "00-12-31.000")
        self.assertEqual(detect.clip_timestamp(59.9996), "00-01-00.000")

    def test_clamps_start_and_end_and_skips_rejected_events(self):
        status, run = self.run_cut([self.event(5, "self_elimination"), self.event(19.5), self.event(10, None, False)], self.encode)
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 2)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(float(commands[0][commands[0].index("-ss") + 1]), 0)
        self.assertEqual(float(commands[0][commands[0].index("-t") + 1]), 8)
        self.assertEqual(float(commands[1][commands[1].index("-ss") + 1]), 9.5)
        self.assertEqual(float(commands[1][commands[1].index("-t") + 1]), 10.5)
        self.assertTrue((self.destination / "video with spaces_00-00-05.000_self_elimination.mp4").is_file())
        self.assertTrue((self.destination / "video with spaces_00-00-19.500_eliminated_by.mp4").is_file())
        self.assertEqual(self.video.read_bytes(), b"original recording")

    def test_rerun_preserves_existing_clips(self):
        self.run_cut([self.event(12)], self.encode)
        clip = next(self.destination.glob("*.mp4"))
        clip.write_bytes(b"keep this file")
        status, run = self.run_cut([self.event(12)], self.encode)
        self.assertEqual(status, 0)
        run.assert_not_called()
        self.assertEqual(clip.read_bytes(), b"keep this file")

    def test_ffmpeg_failure_never_publishes_partial_clip(self):
        def fail(command, **kwargs):
            Path(command[-1]).write_bytes(b"partial")
            raise subprocess.CalledProcessError(1, command, stderr="test encoder failure")
        status, _ = self.run_cut([self.event(12)], fail)
        self.assertEqual(status, 1)
        self.assertFalse(list(self.destination.glob("*.mp4")))
        manifest = json.loads(next(self.destination.glob("clips_manifest_*.json")).read_text())
        self.assertEqual(manifest["clips"][0]["status"], "failed")
        self.assertIn("test encoder failure", manifest["clips"][0]["error"])

    def test_invalid_or_duplicate_events_fail_before_writing(self):
        for events in [[self.event(-1)], [self.event(20)], [self.event(float("nan"))],
                       [self.event(10, "color_candidate")], [self.event(10), self.event(10)]]:
            with self.assertRaises(ValueError):
                self.run_cut(events, self.encode)
            self.assertFalse(self.destination.exists())

    def test_report_must_match_video_and_phrase_method(self):
        path = self.root / "report.json"
        for method, video in [("color", str(self.video)), ("phrases", str(self.root / "wrong.mp4"))]:
            path.write_text(json.dumps({"method": method, "video": video, "events": []}))
            with self.assertRaises(ValueError):
                detect.load_detection_report(path, self.video)

    def test_cli_reuses_report_without_ocr_or_crop(self):
        path = self.root / "report.json"
        events = [self.event(12)]
        path.write_text(json.dumps({"method": "phrases", "video": str(self.video), "events": events}))
        args = ["detect.py", "clip", str(self.video), "--from-report", str(path), "--out", str(self.destination)]
        with patch("sys.argv", args), patch.object(detect.shutil, "which", return_value="ffmpeg"), patch.object(detect, "cut_event_clips", return_value=0) as cut, patch.object(detect, "samples") as scan:
            self.assertEqual(detect.main(), 0)
        scan.assert_not_called()
        cut.assert_called_once_with(self.video, events, self.destination)


if __name__ == "__main__":
    unittest.main()

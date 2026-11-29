"""Inspect video frames and detect red elimination banners, optionally verifying text."""

import argparse
import base64
import csv
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

try:
    import cv2
    import numpy as np
except ImportError:
    sys.exit("Error: OpenCV is missing. Run: py -m pip install opencv-python")


def number(value):
    result = float(value)
    if not math.isfinite(result):
        raise argparse.ArgumentTypeError("must be a finite number")
    return result


def timestamp(seconds):
    return f"{int(seconds // 60)}:{seconds % 60:06.3f}"


def samples(video, start, end, rate):
    capture = cv2.VideoCapture(str(video))
    try:
        if not capture.isOpened():
            raise ValueError(f"cannot open video: {video}")
        fps = capture.get(cv2.CAP_PROP_FPS)
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if not math.isfinite(fps) or fps <= 0 or count <= 0:
            raise ValueError("video has no usable frame rate/frame count")
        if start >= count / fps:
            raise ValueError("start time is beyond the video")
        if rate > fps:
            raise ValueError(f"sample rate must not exceed video FPS ({fps:g})")
        index = 0
        last_frame = -1
        while True:
            target = start + index / rate
            frame_number = round(target * fps)
            if (end is not None and target > end + 1e-8) or frame_number >= count:
                break
            index += 1
            if frame_number == last_frame:
                continue
            capture.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
            ok, frame = capture.read()
            if not ok:
                raise ValueError(f"failed to decode frame at {target:.3f}s")
            last_frame = frame_number
            yield frame_number / fps, frame
    finally:
        capture.release()


def save(path, frame):
    if not cv2.imwrite(str(path), frame):
        raise ValueError(f"could not save image: {path}")


def red_mask(image, args):
    """Return white where pixels match either side of the red hue wrap."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    low = cv2.inRange(hsv, (0, args.s_min, args.v_min),
                      (args.h_low_max, 255, 255))
    high = cv2.inRange(hsv, (args.h_high_min, args.s_min, args.v_min),
                       (179, 255, 255))
    return cv2.bitwise_or(low, high)


def classify_phrase(text):
    """Match banner wording, ignoring case and repeated/newline whitespace."""
    normalized = " ".join(text.casefold().split())
    matches = []
    for phrase, label in [(r"\beliminated by\b", "eliminated_by"),
                          (r"\beliminated self\b", "self_elimination")]:
        match = re.search(phrase, normalized)
        if match:
            matches.append((match.start(), label))
    # The first phrase wins if a player's name itself contains another phrase.
    return min(matches)[1] if matches else None


# Windows provides local OCR. No cloud service, API key, or extra Python package
# is needed. Each batch runs in Windows PowerShell, which exposes WinRT types.
WINDOWS_OCR = r'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Await($operation, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}
try {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
        [Windows.Globalization.Language]::new('en-US'))
    if ($null -eq $engine) { throw 'English Windows OCR is unavailable. Install an English language OCR capability in Windows Settings.' }
    $paths = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $results = @(foreach ($path in $paths) {
        $stream = $bitmap = $null
        try {
            $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
            $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
            $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            [string]$result.Text
        } finally {
            if ($null -ne $bitmap) { $bitmap.Dispose() }
            if ($null -ne $stream) { $stream.Dispose() }
        }
    })
    [Console]::Out.WriteLine((ConvertTo-Json -InputObject $results -Compress))
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
'''


def ocr_images(paths):
    """Read a small batch of local images with Windows' English OCR engine."""
    if sys.platform != "win32":
        raise ValueError("phrase verification needs Windows OCR; use --method color on other systems")
    encoded = base64.b64encode(WINDOWS_OCR.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            input=json.dumps([str(Path(path).resolve()) for path in paths]),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, check=True,
        )
    except FileNotFoundError as error:
        raise ValueError("Windows PowerShell was not found; use --method color for color-only detection") from error
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Windows OCR failed: {error.stderr.strip()}") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("Windows OCR timed out; color-only detection is available with --method color") from error
    try:
        texts = json.loads(result.stdout.lstrip("\ufeff"))
    except json.JSONDecodeError as error:
        raise ValueError("Windows OCR returned an invalid response") from error
    if not isinstance(texts, list) or len(texts) != len(paths):
        raise ValueError("Windows OCR returned an unexpected number of results")
    return texts


def verify_banner(video, onset, text_crop, verify_window):
    """Check five frames around a candidate; retain its original color onset."""
    capture = cv2.VideoCapture(str(video))
    records = []
    try:
        if not capture.isOpened():
            raise ValueError(f"cannot reopen video for phrase verification: {video}")
        fps = capture.get(cv2.CAP_PROP_FPS)
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        seen = set()
        with tempfile.TemporaryDirectory(prefix="clipper_ocr_") as directory:
            paths = []
            for offset in [-0.2, 0, verify_window / 3, 2 * verify_window / 3, verify_window]:
                index = max(0, round((onset + offset) * fps))
                if index >= count or index in seen:
                    continue
                seen.add(index)
                capture.set(cv2.CAP_PROP_POS_FRAMES, index)
                ok, frame = capture.read()
                if not ok:
                    raise ValueError(f"could not decode OCR frame at {index / fps:.3f}s")
                height, width = frame.shape[:2]
                left, top, right, bottom = text_crop
                crop = frame[int(top * height):int(bottom * height),
                             int(left * width):int(right * width)]
                if crop.size == 0:
                    raise ValueError("text crop is smaller than one pixel")
                # Bright lettering becomes dark text on a light background.
                gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
                white = cv2.inRange(hsv, (0, 0, 170), (179, 100, 255))
                white = 255 - white
                transform = np.float32([[1, 0.2, -0.2 * white.shape[0]], [0, 1, 0]])
                upright = cv2.warpAffine(white, transform, (white.shape[1], white.shape[0]),
                                          borderValue=255)
                # This condensed italic font needs horizontal stretching. Three
                # views help OCR separate words without guessing missing spaces.
                for name, view in [("gray", 255 - gray), ("white", white), ("upright", upright)]:
                    view = cv2.resize(view, None, fx=3, fy=2, interpolation=cv2.INTER_CUBIC)
                    if max(view.shape) > 3900:
                        factor = 3900 / max(view.shape)
                        view = cv2.resize(view, None, fx=factor, fy=factor)
                    view = cv2.copyMakeBorder(view, 30, 30, 30, 30,
                                              cv2.BORDER_CONSTANT, value=255)
                    path = Path(directory) / f"frame_{index}_{name}.png"
                    save(path, view)
                    paths.append(path)
                records.append({"seconds": index / fps})
            texts = ocr_images(paths)
            for i, record in enumerate(records):
                views = texts[3 * i:3 * i + 3]
                labels = [classify_phrase(text) for text in views]
                record.update(texts=views, label=next((label for label in labels if label), None))
    finally:
        capture.release()
    labels = [record["label"] for record in records if record["label"]]
    # Require agreement across at least two frames instead of trusting one OCR.
    agreed = [label for label in ["eliminated_by", "self_elimination"]
              if labels.count(label) >= 2]
    if len(agreed) == 1:
        return agreed[0], records
    return None, records


EVENT_TYPES = {"eliminated_by", "self_elimination"}


def clip_timestamp(seconds):
    """Windows-safe HH-MM-SS.mmm, including subsecond detection precision."""
    total_ms = round(seconds * 1000)
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}-{minutes:02d}-{secs:02d}.{millis:03d}"


def load_detection_report(path, video):
    """Reuse a phrase report for this exact video without rescanning it."""
    try:
        with path.open(encoding="utf-8-sig") as handle:
            report = json.load(handle)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid detection report: {path}") from error
    if not isinstance(report, dict) or report.get("method") != "phrases":
        raise ValueError("cutting requires a phrase-verified detection report")
    recorded_video = report.get("video")
    if not isinstance(recorded_video, str) or Path(recorded_video).resolve() != video.resolve():
        raise ValueError("the detection report belongs to a different video")
    events = report.get("events")
    if not isinstance(events, list):
        raise ValueError("detection report has no valid events list")
    return events


def cut_event_clips(video, events, destination):
    """Cut 10s before/3s after verified banner onsets; never replace files."""
    video = video.resolve()
    if not video.is_file():
        raise ValueError(f"missing video file: {video}")
    if shutil.which("ffmpeg") is None:
        raise ValueError("FFmpeg was not found. Make sure ffmpeg is on your PATH.")
    capture = cv2.VideoCapture(str(video))
    try:
        fps = capture.get(cv2.CAP_PROP_FPS)
        count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        if not capture.isOpened() or not math.isfinite(fps) or fps <= 0 or not math.isfinite(count) or count <= 0:
            raise ValueError(f"cannot determine video duration: {video}")
        video_duration = count / fps
    finally:
        capture.release()

    # Validate the complete plan before writing any clips.
    planned = []
    filenames = set()
    for event in events:
        if not isinstance(event, dict) or type(event.get("accepted")) is not bool:
            raise ValueError("invalid event in detection report")
        if not event["accepted"]:
            continue
        label, onset = event.get("label"), event.get("onset_seconds")
        if not isinstance(label, str) or label not in EVENT_TYPES:
            raise ValueError("only eliminated_by and self_elimination events can be cut")
        if type(onset) not in (int, float) or not math.isfinite(onset) or not 0 <= onset < video_duration:
            raise ValueError(f"event onset is outside this video: {onset}")
        filename = f"{video.stem}_{clip_timestamp(onset)}_{label}.mp4"
        if filename in filenames:
            raise ValueError(f"duplicate event filename in report: {filename}")
        filenames.add(filename)
        start, end = max(0, onset - 10), min(video_duration, onset + 3)
        planned.append({"onset_seconds": onset, "event_type": label,
                        "start_seconds": start, "end_seconds": end,
                        "duration_seconds": end - start, "filename": filename})
    if not planned:
        print("No verified events to cut.")
        return 0

    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    results = []
    for plan in planned:
        output = destination / plan["filename"]
        result = dict(plan, output=str(output))
        if output.exists():
            result["status"] = "skipped_existing"
            print(f"Skipped existing output: {output}", flush=True)
            results.append(result)
            continue
        try:
            # Encode into our own temporary directory. A failed FFmpeg run
            # cannot leave a partial MP4 under the final filename.
            with tempfile.TemporaryDirectory(prefix=".clipper_", dir=destination) as directory:
                staged = Path(directory) / "clip.mp4"
                command = [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
                    "-ss", str(plan["start_seconds"]), "-i", str(video),
                    "-t", str(plan["duration_seconds"]),
                    "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(staged),
                ]
                subprocess.run(command, check=True, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
                # Exclusive creation protects even if another run creates the
                # same name while FFmpeg is encoding. Existing files survive.
                try:
                    target = output.open("xb")
                except FileExistsError:
                    result["status"] = "skipped_existing"
                    print(f"Skipped existing output: {output}", flush=True)
                else:
                    try:
                        with target, staged.open("rb") as source:
                            shutil.copyfileobj(source, target)
                    except OSError:
                        # This file was exclusively created by this operation.
                        output.unlink(missing_ok=True)
                        raise
                    result["status"] = "created"
                    print(f"Saved: {output}", flush=True)
        except subprocess.CalledProcessError as error:
            result.update(status="failed", error=error.stderr.strip() or f"FFmpeg exit code {error.returncode}")
            print(f"Error cutting {plan['filename']}: {result['error']}", file=sys.stderr)
        except OSError as error:
            result.update(status="failed", error=str(error))
            print(f"Error cutting {plan['filename']}: {error}", file=sys.stderr)
        results.append(result)

    # Each invocation gets a new manifest, including reruns that skip clips.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination,
                                     prefix="clips_manifest_", suffix=".json", delete=False) as handle:
        json.dump({"video": str(video), "timing_reference": "banner_onset",
                   "seconds_before": 10, "seconds_after": 3, "clips": results}, handle, indent=2)
        manifest = handle.name
    created = sum(row["status"] == "created" for row in results)
    skipped = sum(row["status"] == "skipped_existing" for row in results)
    failed = sum(row["status"] == "failed" for row in results)
    print(f"Clips: {created} created, {skipped} skipped, {failed} failed. Manifest: {manifest}")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["frames", "inspect", "detect", "clip"],
                        help="clip detects verified events and saves an MP4 for each")
    parser.add_argument("video", type=Path)
    parser.add_argument("--method", choices=["phrases", "color"], default="phrases",
                        help="detect: verify banner phrases (default), or original color-only mode")
    parser.add_argument("--text-crop", nargs=4, type=number,
                        default=[0.20, 0.94, 0.80, 0.99],
                        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                        help="OCR crop, verified against both real banner types; separate from color crop")
    parser.add_argument("--verify-window", type=number, default=0.6,
                        help="check five frames from onset-0.2 through onset+this many seconds (default: 0.6)")
    parser.add_argument("--report", type=Path,
                        help="save JSON of all color candidates and phrase decisions; refuses overwriting")
    parser.add_argument("--from-report", type=Path,
                        help="clip mode: reuse a saved phrase report for this video instead of rescanning")
    parser.add_argument("--start", type=number, help="seconds; frames/inspect default: 9")
    parser.add_argument("--end", type=number, help="seconds; frames/inspect default: 13")
    parser.add_argument("--fps", type=number, default=5, help="sample rate (default: 5)")
    parser.add_argument("--crop", nargs=4, type=number, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                        help="normalized edges, each between 0 and 1; clip mode defaults to "
                             "0.35 0.965 0.65 0.99; supply --crop to override")
    parser.add_argument("--threshold", type=number, default=0.50,
                        help="minimum red fraction of crop (default: 0.50)")
    parser.add_argument("--guard-crop", nargs=4, type=number,
                        default=[0.35, 0.10, 0.65, 0.80],
                        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                        help="area above banner used to reject red screen transitions")
    parser.add_argument("--max-guard-red", type=number, default=0.50,
                        help="reject if this fraction of guard area is red (default: 0.50)")
    parser.add_argument("--hold", type=number, default=0.4,
                        help="minimum time between first/last positive sample (default: 0.4s)")
    parser.add_argument("--release", type=number, default=0.6,
                        help="continuous absence before rearming (default: 0.6s)")
    parser.add_argument("--s-min", type=int, default=100)
    parser.add_argument("--v-min", type=int, default=80)
    parser.add_argument("--h-low-max", type=int, default=2)
    parser.add_argument("--h-high-min", type=int, default=170)
    parser.add_argument("--out", type=Path,
                        help="export directory; defaults beneath outputs/frames, outputs/inspections, "
                             "or outputs/clips beside this script; existing clips are skipped")
    args = parser.parse_args()
    if args.mode == "clip" and args.crop is None:
        args.crop = [0.35, 0.965, 0.65, 0.99]
    start = args.start if args.start is not None else (0 if args.mode in ("detect", "clip") else 9)
    end = args.end if args.end is not None else (None if args.mode in ("detect", "clip") else 13)
    if not args.video.is_file():
        parser.error(f"missing video file: {args.video}")
    if args.verify_window <= 0:
        parser.error("verify-window must be greater than zero")
    if args.report and args.report.exists():
        parser.error(f"report already exists: {args.report}; choose a new filename")
    if args.report and args.mode not in ("detect", "clip"):
        parser.error("--report is only available in detect or clip mode")
    if args.from_report and args.mode != "clip":
        parser.error("--from-report is only available in clip mode")
    if args.mode == "clip" and args.method != "phrases":
        parser.error("clip mode requires --method phrases so event types are verified")
    if args.mode == "clip" and shutil.which("ffmpeg") is None:
        parser.error("FFmpeg was not found. Make sure ffmpeg is on your PATH.")
    if args.from_report and (args.report or args.start is not None or args.end is not None):
        parser.error("--from-report cannot be combined with --report, --start, or --end")
    if start < 0 or (end is not None and end <= start) or args.fps <= 0:
        parser.error("require start >= 0, end > start, and fps > 0")
    if not 0 < args.threshold <= 1 or args.hold <= 0 or args.release <= 0:
        parser.error("require 0 < threshold <= 1, hold > 0, and release > 0")
    if not 0 < args.max_guard_red <= 1:
        parser.error("max-guard-red must be greater than 0 and at most 1")
    if not (0 <= args.s_min <= 255 and 0 <= args.v_min <= 255
            and 0 <= args.h_low_max < args.h_high_min <= 179):
        parser.error("invalid HSV limits: H is 0..179; S and V are 0..255")
    if args.mode != "frames" and not args.from_report and args.crop is None:
        parser.error("inspect/detect/clip requires --crop LEFT TOP RIGHT BOTTOM")
    for rectangle in [args.crop, args.guard_crop, args.text_crop]:
        if rectangle is None:
            continue
        left, top, right, bottom = rectangle
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            parser.error("crop must satisfy 0 <= left < right <= 1 and 0 <= top < bottom <= 1")

    clip_destination = args.out or Path(__file__).resolve().parent / "outputs" / "clips" / args.video.stem
    if args.from_report:
        events = load_detection_report(args.from_report, args.video)
        return cut_event_clips(args.video, events, clip_destination)

    output = None
    if args.mode in ("frames", "inspect"):
        # Keep generated files organized even when launched from another folder.
        category = "frames" if args.mode == "frames" else "inspections"
        output = args.out or (
            Path(__file__).resolve().parent / "outputs" / category
            / f"{args.video.stem}_{args.mode}"
        )
        if output.exists():
            parser.error(f"export directory already exists: {output}. "
                         "Use --out with a new directory; existing files are preserved.")
        output.mkdir(parents=True, exist_ok=False)

    active = False
    candidate = absent = previous = None
    detections = 0
    events = []
    rows = []
    for time, frame in samples(args.video.resolve(), start, end, args.fps):
        label = f"{time:08.3f}s"
        if args.mode == "frames":
            save(output / f"frame_{label}.png", frame)
            continue
        height, width = frame.shape[:2]
        left, top, right, bottom = args.crop
        x1, y1 = int(left * width), int(top * height)
        x2, y2 = int(right * width), int(bottom * height)
        if x2 <= x1 or y2 <= y1:
            raise ValueError("crop is smaller than one pixel")
        crop = frame[y1:y2, x1:x2]
        # OpenCV hue wraps at 180, so red needs two intervals.
        mask = red_mask(crop, args)
        fraction = cv2.countNonZero(mask) / mask.size
        gl, gt, gr, gb = args.guard_crop
        gx1, gy1, gx2, gy2 = int(gl * width), int(gt * height), int(gr * width), int(gb * height)
        if gx2 <= gx1 or gy2 <= gy1:
            raise ValueError("guard crop is smaller than one pixel")
        guard_mask = red_mask(frame[gy1:gy2, gx1:gx2], args)
        guard_fraction = cv2.countNonZero(guard_mask) / guard_mask.size
        transition = guard_fraction >= args.max_guard_red
        positive = fraction >= args.threshold and not transition
        if args.mode == "inspect":
            annotated = frame.copy()
            cv2.rectangle(annotated, (x1, y1), (x2 - 1, y2 - 1), (0, 255, 0), 2)
            cv2.rectangle(annotated, (gx1, gy1), (gx2 - 1, gy2 - 1), (0, 255, 255), 2)
            save(output / f"frame_{label}.png", annotated)
            save(output / f"crop_{label}.png", crop)
            save(output / f"mask_{label}.png", mask)
            rows.append((f"{time:.6f}", f"{fraction:.6f}",
                         f"{guard_fraction:.6f}", int(transition), int(positive)))
            continue
        if transition:
            # A red transition is not a new elimination. Stay latched until
            # the bottom strip really disappears, including after the wipe.
            active = True
            candidate = absent = None
            continue
        if positive:
            absent = None
            if not active:
                if candidate is None:
                    candidate = time
                    previous = time - 1 / args.fps
                if time - candidate + 1e-8 >= args.hold:
                    event_label = "color_candidate"
                    evidence = []
                    if args.method == "phrases":
                        event_label, evidence = verify_banner(
                            args.video.resolve(), candidate, args.text_crop, args.verify_window)
                    events.append({"onset_seconds": candidate, "previous_sample_seconds": max(start, previous),
                                   "color_confirmed_seconds": time, "label": event_label,
                                   "accepted": event_label is not None, "verification": evidence})
                    if event_label:
                        print(f"{event_label}: banner onset {timestamp(candidate)} ({candidate:.3f}s); "
                              f"sampled onset interval ({max(start, previous):.3f}, {candidate:.3f}]s; "
                              f"color confirmed at {time:.3f}s", flush=True)
                        detections += 1
                    # Even a rejected color candidate is latched until release;
                    # nearby OCR attempts must not become duplicate events.
                    active = True
        else:
            candidate = None
            if active:
                if absent is None:
                    absent = time
                if time - absent + 1e-8 >= args.release:
                    active = False
                    absent = None
    if output:
        if args.mode == "inspect":
            with (output / "scores.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["seconds", "red_fraction", "guard_red_fraction",
                                 "transition_rejected", "frame_eligible"])
                writer.writerows(rows)
        print(f"Saved inspection files: {output.resolve()}")
    elif not detections:
        print("No sustained banner detected with these settings.")
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf-8") as handle:
            json.dump({"video": str(args.video.resolve()), "method": args.method,
                       "settings": {"crop": args.crop, "text_crop": args.text_crop,
                                    "guard_crop": args.guard_crop, "threshold": args.threshold,
                                    "fps": args.fps, "hold": args.hold, "release": args.release,
                                    "max_guard_red": args.max_guard_red, "s_min": args.s_min,
                                    "v_min": args.v_min, "h_low_max": args.h_low_max,
                                    "h_high_min": args.h_high_min, "verify_window": args.verify_window,
                                    "start": start, "end": end},
                       "color_candidates": len(events), "detections": detections,
                       "events": events}, handle, indent=2)
    if args.mode == "clip":
        return cut_event_clips(args.video, events, clip_destination)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, cv2.error) as error:
        sys.exit(f"Error: {error}")

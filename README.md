# Clipper

Clipper finds elimination banners in your own **THE FINALS** recordings, then exports MP4 clips covering **10 seconds before and 3 seconds after the sampled banner onset**. Windows OCR verifies `Eliminated by` (`eliminated_by`) or `Eliminated self` (`self_elimination`). Banner onset is not necessarily the exact death time. Cuts stop at the video's boundaries.

## Which file should I use?

| File | Role |
| --- | --- |
| `detect.py` | Main automatic tool. In `clip` mode it detects banners, verifies their wording, and calls FFmpeg to export clips. |
| `clip.py` | Separate manual cutter for a timestamp you enter yourself. |
| `test_detect.py` | Automated checks for phrase recognition and event grouping. |
| `test_cutting.py` | Automated checks for cutting boundaries, filenames, report reuse, and overwrite protection. |

These are different parts of the current project, not old and new copies of the same program. Keep all four files. For automatic clipping, run **`detect.py clip`**; you do not need to run `clip.py` afterward.

## Windows setup

Requirements:

- Windows 10/11 with **Windows PowerShell** (`powershell.exe`) and **English (`en-US`) Windows OCR** support. If OCR is unavailable, install the English OCR language capability through Windows Settings.
- Python 3 with pip and the Windows `py` launcher for setup; tested with **Python 3.11**.
- **OpenCV** and **NumPy**, installed below.
- **FFmpeg** on `PATH`, with `libx264` and AAC encoding available. Check with `ffmpeg -version`.

From the project root in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
New-Item -ItemType Directory -Force recordings | Out-Null
```

No environment activation is needed. Copy a recording into `recordings`; replace the example filename below with your own.

## Detect and export

One command performs both detection and cutting. This command was verified on the complete third recording:

```powershell
.\.venv\Scripts\python.exe detect.py clip "recordings\finals clip 3.mp4"
```

Clips and a run manifest go to `outputs\clips\finals clip 3\`. For example:

```text
finals clip 3_00-12-31.000_self_elimination.mp4
```

The timestamp is `HH-MM-SS.mmm` in the source recording. Inputs are preserved; existing clip filenames are skipped.

`clip` mode defaults to crop `0.35 0.965 0.65 0.99`. Override it with normalized **left, top, right, bottom** edges:

```powershell
.\.venv\Scripts\python.exe detect.py clip "recordings\finals clip 3.mp4" --crop 0.35 0.965 0.65 0.99
```

Use `--out "outputs\clips\my-run"` for another destination. `clip.py` remains the separate manual-timestamp cutter.

For a manually chosen timestamp instead, use:

```powershell
.\.venv\Scripts\python.exe clip.py "recordings\finals clip 3.mp4" 12:31
```

Manual outputs are saved beside the input video; existing filenames are refused. The `clip` subcommand above and the separate `clip.py` file are two different ways to use Clipper.

## What has been verified

- **Detection, match 2:** phrase verification retained all 11 previously confirmed banners and rejected the five reviewed false alarms.
- **Detection, match 3:** all 17 color candidates were reviewed: 12 opponent banners, one self-elimination at **12:31.0**, and four correctly rejected non-banners.
- **Exports:** all 13 match-three MP4s had the expected durations, video, and audio. A rerun skipped them without changing their content hashes. Successful exports alone do **not** establish detection accuracy.
- **Default crop:** two fresh full match-three runs, with the crop omitted versus explicitly supplied, produced identical candidate timestamps, labels, decisions, and 13 clip filenames. Exports used separate temporary folders; existing clips were unchanged.
- **Automated checks:** 14 tests passed, covering phrase handling, event grouping, cutting boundaries, overwrite protection, and failure handling.
- **After cleanup:** all 14 tests passed again. A fresh detect-and-export run on `finals clip 1 cut.mp4` found `eliminated_by` at **1:13.8** and created one MP4 with verified audio, video, and the expected duration, shortened at the source's end.

```powershell
.\.venv\Scripts\python.exe -m unittest -v test_detect test_cutting
```

These are results on reviewed recordings, not proof that every death is found: the initial color detector can miss banners. Different HUD layouts, resolutions, or languages may need adjustment.

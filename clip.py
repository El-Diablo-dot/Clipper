"""Cut a clip around a manually entered death timestamp using FFmpeg."""

import argparse
from pathlib import Path
import re
import subprocess
import sys


def parse_timestamp(value):
    """Convert M:SS to seconds; seconds must be between 00 and 59."""
    if not re.fullmatch(r"[0-9]+:[0-5][0-9]", value):
        raise argparse.ArgumentTypeError(
            "timestamp must use M:SS format (for example, 1:14 or 0:05); "
            "seconds must be 00 through 59."
        )
    minutes, seconds = value.split(":")
    return int(minutes) * 60 + int(seconds)


def main():
    parser = argparse.ArgumentParser(
        description="Save 10 seconds before and 3 seconds after a death timestamp."
    )
    parser.add_argument("video", type=Path, help="input video filename")
    parser.add_argument("timestamp", type=parse_timestamp, help="death time in M:SS")
    args = parser.parse_args()

    # Absolute paths also prevent filenames beginning with '-' becoming options.
    source = args.video.resolve()
    if not source.is_file():
        parser.error(f"input file does not exist or is not a file: {source}")

    death_seconds = args.timestamp
    start = max(0, death_seconds - 10)
    end = death_seconds + 3
    duration = end - start
    output = source.with_name(f"{source.stem}_clip_{start}-{end}.mp4")
    if output.exists():
        parser.error(f"output already exists; nothing was overwritten: {output}")

    # A list passes each argument separately, including paths containing spaces.
    # Re-encoding permits accurate cuts instead of snapping to keyframes.
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
        "-ss", str(start), "-i", str(source), "-t", str(duration),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart",
        str(output),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    except FileNotFoundError:
        print("Error: FFmpeg was not found. Make sure ffmpeg is on your PATH.",
              file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"Error: FFmpeg failed (exit code {error.returncode}).", file=sys.stderr)
        print(error.stderr.strip() or "FFmpeg supplied no error details.", file=sys.stderr)
        print(f"If a partial output was created, inspect it before retrying: {output}",
              file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Error: could not run FFmpeg: {error}", file=sys.stderr)
        return 1

    print(f"Saved: {output}")
    print(f"Requested range: {start}s to {end}s ({duration}s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

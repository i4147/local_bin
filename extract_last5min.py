#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import sys

from moviepy.editor import AudioFileClip

if __name__ == "__main__":
    file: str = sys.argv[1]
    output: str = "last_5_minutes.mp3"

    print("Loading file and extracting last 5 minutes...")
    audio = AudioFileClip(file)
    duration = audio.duration

    # Start 5 minutes (300 seconds) before the end
    start_time = max(0, duration - 300)

    clip = audio.subclip(start_time, duration)
    print(f"Writing {output} ({duration / 60:.1f} min total → last 5 min)...")
    clip.write_audioclip(output, bitrate="320k", fps=44100)
    print("Done! 🎉")

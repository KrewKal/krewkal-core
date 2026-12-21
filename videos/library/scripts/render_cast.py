"""Render an asciinema v3 cast to a 1920x1080 MP4, offline and deterministic.

The cast is replayed through the ``pyte`` terminal emulator and each screen state is drawn
with Pillow, then piped to ffmpeg as raw frames. No browser and no network are needed.

    uv run --with pyte --with pillow python render_cast.py in.cast out.mp4 [--audio a.wav]

Frames are drawn only when the screen changes; unchanged frames are reused.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pyte
from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
FPS = 30
FFMPEG = "/opt/homebrew/bin/ffmpeg"
FONT = "/System/Library/Fonts/Menlo.ttc"
BG = (24, 26, 33)
FG = (220, 223, 228)
PALETTE = {
    "black": (40, 42, 54),
    "red": (255, 95, 95),
    "green": (95, 215, 135),
    "brown": (230, 200, 110),
    "yellow": (230, 200, 110),
    "blue": (110, 160, 255),
    "magenta": (200, 140, 230),
    "cyan": (110, 210, 220),
    "white": (150, 162, 180),  # used for the "# " comment lines
    "lightgray": (150, 155, 165),
}
TAIL_S = 3.0


def colour(name: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    """Map a pyte colour name or hex string to RGB."""
    if name == "default":
        return default
    if name in PALETTE:
        return PALETTE[name]
    if len(name) == 6:
        try:
            return (int(name[0:2], 16), int(name[2:4], 16), int(name[4:6], 16))
        except ValueError:
            return default
    return default


def load_events(cast: Path) -> tuple[int, int, list[tuple[float, str]]]:
    """Read a v3 cast: size and (absolute time, output) events."""
    lines = cast.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    cols, rows = header["term"]["cols"], header["term"]["rows"]
    t = 0.0
    events: list[tuple[float, str]] = []
    for line in lines[1:]:
        if not line.strip():
            continue
        delta, kind, data = json.loads(line)
        t += float(delta)
        if kind == "o":
            events.append((t, data))
    return cols, rows, events


class Painter:
    """Draws a pyte screen onto a 1920x1080 RGB frame."""

    def __init__(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows
        self.pad_x, self.pad_y = 60, 50
        self.cell_w = (W - 2 * self.pad_x) / cols
        size = int(self.cell_w / 0.602)
        self.font = ImageFont.truetype(FONT, size, index=0)
        self.bold = ImageFont.truetype(FONT, size, index=1)
        self.cell_h = min(int(size * 1.25), (H - 2 * self.pad_y) // rows)

    def draw(self, screen: pyte.Screen) -> bytes:
        """One raw RGB frame of the current screen."""
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        for y in range(self.rows):
            line = screen.buffer[y]
            for x in range(self.cols):
                ch = line[x]
                if ch.data == " " and ch.bg == "default":
                    continue
                fg = colour(ch.fg, FG)
                if ch.bold and ch.fg == "default":
                    fg = (255, 255, 255)
                bgc = colour(ch.bg, BG)
                px, py = self.pad_x + x * self.cell_w, self.pad_y + y * self.cell_h
                if bgc != BG:
                    d.rectangle([px, py, px + self.cell_w, py + self.cell_h], fill=bgc)
                d.text((px, py), ch.data, font=self.bold if ch.bold else self.font, fill=fg)
        return img.tobytes()


def ffmpeg_command(out: Path, audio: Path | None, seconds: float) -> list[str]:
    """ffmpeg reading raw frames on stdin, with optional quiet music."""
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"]
    cmd += ["-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    if audio:
        cmd += ["-i", str(audio), "-filter:a", "volume=0.4", "-c:a", "aac", "-b:a", "128k"]
        cmd += ["-t", f"{seconds:.3f}"]
    cmd += ["-c:v", "libx264", "-preset", "slow", "-crf", "22", "-pix_fmt", "yuv420p"]
    cmd += ["-tune", "stillimage", "-movflags", "+faststart", str(out)]
    return cmd


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cast", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--audio", type=Path)
    args = ap.parse_args()

    cols, rows, events = load_events(args.cast)
    painter = Painter(cols, rows)
    screen = pyte.Screen(cols, rows)
    stream = pyte.Stream(screen)
    total = int(((events[-1][0] if events else 0.0) + TAIL_S) * FPS) + 1
    cmd = ffmpeg_command(args.out, args.audio, total / FPS)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)  # noqa: S603 - fixed local ffmpeg
    if proc.stdin is None:
        raise SystemExit("ffmpeg has no stdin")
    index = 0
    frame = painter.draw(screen)
    for n in range(total):
        t = n / FPS
        dirty = False
        while index < len(events) and events[index][0] <= t:
            stream.feed(events[index][1])
            index += 1
            dirty = True
        if dirty:
            frame = painter.draw(screen)
        proc.stdin.write(frame)
    proc.stdin.close()
    if proc.wait() != 0:
        raise SystemExit("ffmpeg failed")


if __name__ == "__main__":
    main()

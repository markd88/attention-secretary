"""Normalize a generated pet sprite sheet (7 state rows x N frames) for the desktop pet.

Each cell is cropped to its visible pixels and re-placed on a fresh square cell so that, within a row,
every frame stands on the same ground line (horizontal placement is kept as drawn). This removes the
small jitter image models leave between frames. Rows stay in the fixed order:
idle, play, sleep, running, attention, complete, drag.

Requires Pillow (art tooling only; not a runtime dependency of the app).
"""
import argparse
from pathlib import Path

from PIL import Image

ROWS = 7
STATES = ["idle", "play", "sleep", "running", "attention", "complete", "drag"]


def bbox(cell, threshold):
    alpha = cell.getchannel("A").point(lambda value: 255 if value > threshold else 0)
    return alpha.getbbox()


def prepare(source: Path, output: Path, cols: int, size: int, threshold: int = 24, center_rows=()) -> list[int]:
    sheet = Image.open(source).convert("RGBA")
    cell_w, cell_h = sheet.width // cols, sheet.height // ROWS
    result = Image.new("RGBA", (size * cols, size * ROWS), (0, 0, 0, 0))
    scale = size / max(cell_w, cell_h)
    counts = []
    for row in range(ROWS):
        frames = []
        for col in range(cols):
            cell = sheet.crop((col * cell_w, row * cell_h, (col + 1) * cell_w, (row + 1) * cell_h))
            # Drop faint haze (soft drop shadows, edge noise) so it neither shows on dark desktops nor counts as content.
            alpha = cell.getchannel("A").point(lambda value: 0 if value <= threshold else value)
            cell.putalpha(alpha)
            box = bbox(cell, threshold)
            if box:
                # Keep the model's horizontal placement: centering on the bounding box would shift the cat
                # whenever a prop (an exclamation mark, a sign) sits on one side.
                frames.append((cell.crop(box), (box[0] + box[2]) / 2 - cell_w / 2))
        if not frames:
            raise ValueError(f"Row {row} has no visible frames")
        widths = [frame.width for frame, _ in frames]
        heights = [frame.height for frame, _ in frames]
        # One scale per sheet keeps the cat the same size in every state; shrink only if a frame would not fit.
        fit = min(1.0, (size * 0.92) / (max(max(widths), max(heights)) * scale))
        for col, (frame, offset) in enumerate(frames):
            w, h = max(1, round(frame.width * scale * fit)), max(1, round(frame.height * scale * fit))
            frame = frame.resize((w, h), Image.LANCZOS)
            # Rows where the whole drawing should hold still (e.g. typing at a laptop) are centered on their content.
            drift = 0 if row in center_rows else round(offset * scale * fit)
            x = col * size + (size - w) // 2 + drift
            x = min(max(x, col * size), (col + 1) * size - w)
            y = row * size + size - round(size * 0.04) - h  # shared ground line near the bottom of the cell
            result.alpha_composite(frame, (x, y))
        counts.append(len(frames))
    output.parent.mkdir(parents=True, exist_ok=True)
    result.save(output, optimize=True)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cols", type=int, default=4)
    parser.add_argument("--size", type=int, default=256, help="Output cell size in pixels")
    parser.add_argument("--center", action="append", default=[], choices=STATES,
                        help="Center this state's frames on their content so the drawing does not drift sideways")
    args = parser.parse_args()
    centered = {STATES.index(state) for state in args.center}
    print(args.output, prepare(args.source, args.output, args.cols, args.size, center_rows=centered))


if __name__ == "__main__":
    main()

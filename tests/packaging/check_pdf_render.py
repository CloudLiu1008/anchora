"""Optional Poppler cross-check. Keep the diagnostic overlay outside the wheel."""

import subprocess
from pathlib import Path

import anchora as a
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests/fixtures/pdf-v1"


def main():
    out = ROOT / ".local" / "pdf-check"
    out.mkdir(parents=True, exist_ok=True)
    raw = (SAMPLE / "sample.pdf").read_bytes()
    version = a.register(scope_id="check", document_id="d", version_id="v", format="pdf", raw=raw)
    parsed = a.parse(scope_id="check", raw=raw, version=version, parse_id="p")
    subprocess.run(
        [
            "pdftoppm",
            "-q",
            "-r",
            "144",
            "-png",
            "-cropbox",
            "-l",
            "4",
            SAMPLE / "sample.pdf",
            out / "render",
        ],
        check=True,
    )
    sheet = Image.new("RGB", (1160, 980), "#dddddd")
    for i in range(4):
        with Image.open(out / f"render-{i + 1}.png") as raster:
            canvas = raster.convert("RGB")
            ink = raster.convert("L").point(lambda g: 255 if g < 180 else 0)
        draw = ImageDraw.Draw(canvas)
        unaccounted = ImageDraw.Draw(ink)
        rows = [b for b in parsed.blocks if b.locator.page == i + 1]
        assert len(rows) == 3
        for row in rows:
            loc = row.locator
            assert canvas.size == (loc.page_width * 2, loc.page_height * 2)
            box = tuple(round(coord * 2) for coord in loc.bbox)
            # Independent raster check: ink inside each box, no missing ink beyond 2 pt.
            assert ink.crop(box).getbbox() is not None
            x0, y0, x1, y1 = box
            unaccounted.rectangle((x0 - 4, y0 - 4, x1 + 4, y1 + 4), fill=0)
            draw.rectangle(box, outline="#008866", width=1)
        assert ink.getbbox() is None
        sheet.paste(canvas, [(10, 10), (770, 10), (590, 590), (10, 410)][i])
    sheet.save(out / "overlay.png")
    print("Poppler: 12 line boxes at 144 dpi, 4 cropped rotations passed")


if __name__ == "__main__":
    main()

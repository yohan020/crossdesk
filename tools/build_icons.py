"""Build CrossDesk's original icon artwork and native icon containers.

Run from the repository root with: python tools/build_icons.py
Only Pillow is needed. Output is deterministic; no system icon cache is changed.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


def artwork():
    size = 1024
    mask = Image.new("L", (size, size))
    ImageDraw.Draw(mask).rounded_rectangle((96, 96, 928, 928), radius=190, fill=255)
    shadow = Image.new("RGBA", (size, size))
    shadow_mask = Image.new("L", (size, size))
    ImageDraw.Draw(shadow_mask).rounded_rectangle((104, 119, 920, 941), radius=186, fill=70)
    shadow.putalpha(shadow_mask.filter(ImageFilter.GaussianBlur(19)))
    tile = Image.new("RGBA", (size, size))
    pixels = tile.load()
    for y in range(size):
        for x in range(size):
            fraction = min(1, max(0, ((y - 96) * .75 + (x - 96) * .25) / 832))
            pixels[x, y] = tuple(round(a + (b - a) * fraction) for a, b in zip((103, 120, 255), (47, 62, 190))) + (255,)
    tile.putalpha(mask)
    shadow.alpha_composite(tile)
    draw = ImageDraw.Draw(shadow)
    draw.rounded_rectangle((98, 98, 926, 926), radius=188, outline=(211, 219, 255, 105), width=3)

    # Two equal displays form a shared desk; the pointer crosses their seam.
    for left, right in ((210, 492), (532, 814)):
        draw.rounded_rectangle((left, 322, right, 584), radius=29, fill="#3F50C7", outline="#F6F8FF", width=20)
        draw.rounded_rectangle((left + 27, 349, right - 27, 552), radius=8, fill="#687CEE")
        middle = (left + right) // 2
        draw.rounded_rectangle((middle - 9, 582, middle + 9, 634), radius=8, fill="#F6F8FF")
        draw.rounded_rectangle((middle - 63, 625, middle + 63, 644), radius=9, fill="#F6F8FF")

    # A large mint cursor remains readable at 32 px without letters or detail.
    cursor = [(468, 460), (468, 706), (529, 653), (584, 751), (634, 723), (578, 627), (658, 619)]
    cursor_shadow = Image.new("RGBA", (size, size))
    ImageDraw.Draw(cursor_shadow).polygon([(x + 2, y + 12) for x, y in cursor], fill=(19, 31, 108, 120))
    shadow.alpha_composite(cursor_shadow.filter(ImageFilter.GaussianBlur(9)))
    draw = ImageDraw.Draw(shadow)
    draw.polygon(cursor, fill="#91F4D7")
    draw.line(cursor + [cursor[0]], fill="#F7FFFC", width=11, joint="curve")
    return shadow


def main():
    directory = Path(__file__).resolve().parents[1] / "crossdesk" / "assets"
    directory.mkdir(parents=True, exist_ok=True)
    image = artwork()
    image.save(directory / "crossdesk.png", optimize=True)
    image.save(directory / "crossdesk.icns", sizes=[(s, s) for s in (16, 32, 64, 128, 256, 512, 1024)])
    image.save(directory / "crossdesk.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print(f"Created PNG, ICNS and ICO in {directory}")


if __name__ == "__main__":
    main()

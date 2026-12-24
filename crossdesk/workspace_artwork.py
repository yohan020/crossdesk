"""Antialiased workspace shapes, rasterized at their final canvas size."""

from functools import lru_cache

from PIL import Image, ImageDraw

SUPERSAMPLE = 4


@lru_cache(maxsize=48)
def monitor_image(width):
    height = round(width * 96 / 132)
    image = Image.new("RGBA", (width * SUPERSAMPLE, height * SUPERSAMPLE))
    draw = ImageDraw.Draw(image)
    scale = width * SUPERSAMPLE / 132

    def points(values):
        return tuple(round((value + (66 if index % 2 == 0 else 42)) * scale)
                     for index, value in enumerate(values))

    def rounded(bounds, radius, color):
        draw.rounded_rectangle(points(bounds), radius=radius * scale, fill=color)

    rounded((-62, -36, 62, 37), 14, "#DEE4FA")
    rounded((-57, -37, 57, 33), 11, "#5263F3")
    rounded((-52, -32, 52, 28), 7, "#F8F9FF")
    for line in ((0, 35, 0, 43), (-17, 44, 17, 44)):
        draw.line(points(line), fill="#8997D9", width=max(1, round(3 * scale)))
        for x, y in zip(line[::2], line[1::2]):
            draw.ellipse(points((x - 1.5, y - 1.5, x + 1.5, y + 1.5)), fill="#8997D9")
    pointer = points((34, 5, 34, 26, 39, 21, 44, 30, 48, 27, 43, 19, 50, 18))
    draw.polygon(pointer, fill="#3044C3")
    draw.line(pointer + pointer[:2], fill="white", width=max(1, round(scale)), joint="curve")
    return image.resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=48)
def neighbour_image(width, height, active):
    image = Image.new("RGBA", ((width + 8) * SUPERSAMPLE, (height + 8) * SUPERSAMPLE))
    draw = ImageDraw.Draw(image)
    def bounds(values):
        return tuple(round((value + 4) * SUPERSAMPLE) for value in values)
    radius = min(12, height / 2) * SUPERSAMPLE
    draw.rounded_rectangle(bounds((0, 2, width, height + 2)), radius=radius,
                           fill="#E1E6F9" if active else "#E7EBF9")
    draw.rounded_rectangle(bounds((0, 0, width, height)), radius=radius, fill="white",
                           outline="#C2CCFF" if active else "white", width=SUPERSAMPLE)
    return image.resize((width + 8, height + 8), Image.Resampling.LANCZOS)

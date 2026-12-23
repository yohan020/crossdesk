"""Screen geometry, independent of native input and networking."""

from dataclasses import dataclass

SIDES = ("left", "right", "top", "bottom")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


@dataclass(frozen=True)
class Screen:
    x: int
    y: int
    width: int
    height: int

    def clamp(self, x: float, y: float) -> tuple[int, int]:
        return (round(max(self.x, min(self.x + self.width - 1, x))),
                round(max(self.y, min(self.y + self.height - 1, y))))

    def edge(self, x: float, y: float, margin: int = 1) -> str | None:
        # Corners choose the horizontal neighbour first.
        if x <= self.x + margin:
            return "left"
        if x >= self.x + self.width - 1 - margin:
            return "right"
        if y <= self.y + margin:
            return "top"
        if y >= self.y + self.height - 1 - margin:
            return "bottom"
        return None

    def fraction(self, side: str, x: float, y: float) -> float:
        value = ((y - self.y) / max(1, self.height - 1) if side in ("left", "right")
                 else (x - self.x) / max(1, self.width - 1))
        return max(0.0, min(1.0, value))

    def entry(self, side: str, fraction: float, inset: int = 3) -> tuple[int, int]:
        fraction = max(0.0, min(1.0, fraction))
        if side == "left":
            return self.clamp(self.x + inset, self.y + fraction * (self.height - 1))
        if side == "right":
            return self.clamp(self.x + self.width - 1 - inset,
                              self.y + fraction * (self.height - 1))
        if side == "top":
            return self.clamp(self.x + fraction * (self.width - 1), self.y + inset)
        if side == "bottom":
            return self.clamp(self.x + fraction * (self.width - 1),
                              self.y + self.height - 1 - inset)
        raise ValueError("Unknown screen side")

    def outside(self, side: str, x: float, y: float) -> bool:
        return {"left": x < self.x, "right": x > self.x + self.width - 1,
                "top": y < self.y, "bottom": y > self.y + self.height - 1}[side]

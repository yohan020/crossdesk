"""Shared bounds for persisted input multipliers and their UI controls."""

import math

MIN_MULTIPLIER = 0.25
MAX_SENSITIVITY = 3.0
MAX_SCROLL_SPEED = 6.0


def valid_multiplier(value, maximum):
    return type(value) in (int, float) and math.isfinite(value) and MIN_MULTIPLIER <= value <= maximum


def normalise_multiplier(value, maximum):
    return float(value) if valid_multiplier(value, maximum) else 1.0

"""House style shared by charts and documents.

Colours follow a validated data-visualisation palette: categorical slots are used in fixed
order (never cycled), status colours are reserved for risk levels and always appear together
with an icon and a text label (never colour alone).
"""

from __future__ import annotations

# Text & surfaces
INK = "#191919"
INK_2 = "#666666"
GRID = "#e6e6e6"
SURFACE = "#ffffff"
NEUTRAL = "#efefef"
ACCENT = "#0e3d7e"          # headings / rules (blue 700)
ACCENT_SOFT = "#eaf2fd"     # shaded boxes

# Categorical palette, fixed order (validated adjacent-pair CVD separation)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
# Darker tone of the first three slots (texture ink for print hatching)
SERIES_DARK = ["#1757ac", "#b8531c", "#007a62"]
# Sequential single-hue ramp (blue 100 -> 700)
SEQUENTIAL = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]

# Status palette: reserved for risk levels
STATUS = {"good": "#0aac23", "warning": "#fbb315", "serious": "#f18a59", "critical": "#dc3c3d"}

RISK_STYLE = {
    # overall risk -> (status colour, icon, label)
    "high": (STATUS["critical"], "octagon-exclamation-point", "HIGH"),
    "elevated": (STATUS["serious"], "triangle-exclamation-point", "ELEVATED"),
    "moderate": (STATUS["warning"], "circle-exclamation-point", "MODERATE"),
    "low": (STATUS["good"], "circle-check", "LOW"),
    "insufficient_information": ("#9c9c9c", "circle-question-mark", "INSUFFICIENT INFORMATION"),
}
SEVERITY_STYLE = {
    "high": (STATUS["critical"], "octagon-exclamation-point", "High"),
    "medium": (STATUS["serious"], "triangle-exclamation-point", "Medium"),
    "low": (STATUS["warning"], "info", "Low"),
    "unverified": ("#9c9c9c", "circle-question-mark", "Unverified"),
}

BODY_FONT = "Calibri"            # Word; LibreOffice substitutes metric-compatible Carlito
CHART_FONTS = ["Carlito", "Calibri", "Liberation Sans", "Arial", "DejaVu Sans"]

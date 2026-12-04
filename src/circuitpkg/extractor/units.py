"""Engineering SI unit parsing and formatting utilities (ohms, farads, henries, volts, amps)."""

from __future__ import annotations

import re

_PREFIX_SCALE: dict[str, float] = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "μ": 1e-6,
    "µ": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
}

_VAL_RE = re.compile(
    r"([+-]?\d+(?:\.\d+)?)\s*([pnuμµmkKMG]?)\s*(?:Ω|ohm|ohms|R|F|H|V|A|Hz|W)?",
    re.IGNORECASE,
)
_RKM_RE = re.compile(r"^(\d+)([RrKkMm])(\d+)$")


def parse_si_value(text: str | None) -> float | None:
    """Parse engineering strings like '4.7k', '100nF', '4K7', '120mV@(100mA)', '25V' into base SI float."""
    if not text:
        return None
    s = text.strip()
    if not s:
        return None

    # Take first token before '@', '~', '/', or '(' for specs like "120mV@(100mA)"
    head = re.split(r"[@(（]", s, maxsplit=1)[0].strip()

    # Handle range like "1.71V~3.6V" -> return max bound via helper or parse first value
    if "~" in head:
        head = head.split("~")[-1].strip()

    # Handle European RKM notation like "4K7", "10R5", "2M2"
    rkm = _RKM_RE.match(head)
    if rkm:
        whole, code, frac = rkm.groups()
        val = float(f"{whole}.{frac}")
        scale = {"r": 1.0, "k": 1e3, "m": 1e6}[code.lower()]
        return val * scale

    match = _VAL_RE.search(head)
    if not match:
        return None
    num = float(match.group(1))
    prefix = match.group(2)
    # Preserve 'm' (milli) vs 'M' (mega)
    if prefix in _PREFIX_SCALE:
        scale = _PREFIX_SCALE[prefix]
    else:
        scale = _PREFIX_SCALE.get(prefix.lower(), 1.0)
    return num * scale


def format_ohms(ohms: float) -> str:
    if ohms >= 1e6:
        return f"{ohms / 1e6:.3g}MΩ"
    if ohms >= 1e3:
        return f"{ohms / 1e3:.3g}kΩ"
    return f"{ohms:.3g}Ω"


def format_farads(farads: float) -> str:
    if farads >= 1e-3:
        return f"{farads * 1e3:.3g}mF"
    if farads >= 1e-6:
        return f"{farads * 1e6:.3g}uF"
    if farads >= 1e-9:
        return f"{farads * 1e9:.3g}nF"
    return f"{farads * 1e12:.3g}pF"

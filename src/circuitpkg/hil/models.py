"""Typed data contracts for Hardware-in-the-Loop (HIL) benchtop measurements."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(slots=True)
class DmmReading:
    instrument: str
    mode: str
    value: float | None
    unit: str
    display_raw: str
    range_label: str = ""
    overload: bool = False
    source: str = "live"  # "live" | "replay"
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    raw_hex: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ScopeMetrics:
    instrument: str
    channel: str
    vpp_mv: float | None = None
    vmean_v: float | None = None
    vmin_v: float | None = None
    vmax_v: float | None = None
    freq_hz: float | None = None
    waveform_preview: list[float] = field(default_factory=list)
    source: str = "live"  # "live" | "replay"
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class HilReport:
    project_name: str
    module_id: str
    mode: str  # "live" | "replay"
    dmm_readings: list[dict[str, Any]] = field(default_factory=list)
    scope_metrics: list[dict[str, Any]] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    overall_pass: bool = False
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

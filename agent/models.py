"""Data shapes shared by every part of the project.

Plain dataclasses on purpose: no framework, easy to print, easy to turn into
JSON with `dataclasses.asdict`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class CargoItem:
    """One line of cargo, e.g. "12 pallets of paint"."""

    description: str               # what it is, in the customer's words: "paint"
    pallets: int                   # number of EUR pallets (1.2 m x 0.8 m)
    un_number: str | None = None   # "UN1263" if it is a dangerous good, else None
    is_food: bool = False          # food must never travel next to toxic goods

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ShipmentRequest:
    """Everything we understood from the customer's text."""

    origin: str | None                  # city name, canonical spelling once resolved
    destination: str | None
    items: list[CargoItem] = field(default_factory=list)
    total_weight_kg: float | None = None  # None = unknown, a default per pallet is assumed
    deadline_days: int | None = None      # goods must arrive within N days; None = no deadline
    raw_text: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("raw_text", None)
        return d

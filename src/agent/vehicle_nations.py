"""Offline tech-tree lookup for unambiguous vehicle names."""

from ._nation_index import NATIONS
from .vehicle_names import vehicle_keys


def vehicle_nation(vehicle: str | None) -> str | None:
    for key in vehicle_keys(vehicle):
        if key in NATIONS:
            return NATIONS[key]
    return None

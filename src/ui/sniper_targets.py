"""Compact display of stored firing sectors using standard AreaItem rendering."""
import math
from ..store.sniper_sectors import STEPS


def layout_fan(item, width, height, zoom, *, expanded=False):
    origin, *arc = item.area.geometry
    center = arc[STEPS//2]
    length = math.hypot((center[0]-origin[0])*width, (center[1]-origin[1])*height)
    item.setTransformOriginPoint(origin[0]*width, origin[1]*height)
    item.setScale(1. if expanded else min(1., 41 / max(1., length*zoom)))

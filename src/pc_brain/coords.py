"""DPI-aware multi-monitor coordinate conversion helpers (pure math, zero side effects)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MonitorGeometry:
    """Physical-pixel monitor geometry with effective DPI."""

    index: int
    x: int
    y: int
    width: int
    height: int
    dpi: int = 96
    is_primary: bool = False
    name: str = ""

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def scale(self) -> float:
        return round(max(self.dpi / 96.0, 0.5), 4)

    @property
    def rect_px(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)

    def contains_point(self, px: float, py: float) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom

    def to_dict(self) -> dict[str, Any]:
        return {
            "i": self.index,
            "rect": [self.x, self.y, self.width, self.height],
            "dpi": self.dpi,
            "scale": self.scale,
            "primary": self.is_primary,
            **({"name": self.name} if self.name else {}),
        }


def rect_contains(rect: tuple[int, int, int, int], x: float, y: float) -> bool:
    rx, ry, rw, rh = rect
    return rw > 0 and rh > 0 and rx <= x < rx + rw and ry <= y < ry + rh


def clamp_to_rect(x: float, y: float, rect: tuple[int, int, int, int]) -> tuple[int, int]:
    rx, ry, rw, rh = rect
    if rw <= 0 or rh <= 0:
        return int(round(x)), int(round(y))
    return (
        int(round(max(rx, min(x, rx + rw - 1)))),
        int(round(max(ry, min(y, ry + rh - 1)))),
    )


def rect_changed(a: tuple[int, int, int, int], b: tuple[int, int, int, int], tolerance_px: int = 4) -> bool:
    return any(abs(int(x) - int(y)) > tolerance_px for x, y in zip(a, b))


def physical_to_normalized(x: float, y: float, virtual_desktop: tuple[int, int, int, int]) -> tuple[int, int]:
    """Convert Win32 physical virtual-desktop pixel coordinates to SendInput 0..65535 units."""
    vx, vy, vw, vh = virtual_desktop
    nx = int(round(((x - vx) * 65535.0) / max(vw - 1, 1)))
    ny = int(round(((y - vy) * 65535.0) / max(vh - 1, 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def normalized_to_physical(nx: float, ny: float, virtual_desktop: tuple[int, int, int, int]) -> tuple[int, int]:
    """Inverse of physical_to_normalized for diagnostics/verification."""
    vx, vy, vw, vh = virtual_desktop
    px = vx + (max(0.0, min(65535.0, float(nx))) / 65535.0) * max(vw - 1, 1)
    py = vy + (max(0.0, min(65535.0, float(ny))) / 65535.0) * max(vh - 1, 1)
    return int(round(px)), int(round(py))


def find_monitor_for_point(
    x: float,
    y: float,
    monitors: list[MonitorGeometry],
) -> MonitorGeometry | None:
    if not monitors:
        return None
    for mon in monitors:
        if mon.contains_point(x, y):
            return mon
    # Nearest monitor fallback (for clamped edge coordinates).
    def _dist2(m: MonitorGeometry) -> float:
        cx, cy = clamp_to_rect(x, y, m.rect_px)
        return (cx - x) ** 2 + (cy - y) ** 2

    return min(monitors, key=_dist2)


def find_monitor_for_rect(
    rect: tuple[int, int, int, int],
    monitors: list[MonitorGeometry],
) -> MonitorGeometry | None:
    if not monitors:
        return None
    rx, ry, rw, rh = rect
    best_mon = None
    best_area = -1
    for mon in monitors:
        ix1 = max(rx, mon.x)
        iy1 = max(ry, mon.y)
        ix2 = min(rx + rw, mon.right)
        iy2 = min(ry + rh, mon.bottom)
        area = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if area > best_area:
            best_area = area
            best_mon = mon
    if best_area > 0 and best_mon is not None:
        return best_mon
    return find_monitor_for_point(rx + rw / 2.0, ry + rh / 2.0, monitors)


def physical_to_logical(
    px_x: float,
    px_y: float,
    monitor: MonitorGeometry,
) -> tuple[float, float]:
    scale = max(monitor.dpi / 96.0, 0.5)
    return (px_x - monitor.x) / scale, (px_y - monitor.y) / scale


def logical_to_physical(
    lx: float,
    ly: float,
    monitor: MonitorGeometry,
) -> tuple[int, int]:
    scale = max(monitor.dpi / 96.0, 0.5)
    return int(round(monitor.x + lx * scale)), int(round(monitor.y + ly * scale))


def client_to_screen(client_x: float, client_y: float, client_rect_screen: tuple[int, int, int, int]) -> tuple[int, int]:
    return int(round(client_rect_screen[0] + client_x)), int(round(client_rect_screen[1] + client_y))


def screen_to_client(screen_x: float, screen_y: float, client_rect_screen: tuple[int, int, int, int]) -> tuple[int, int]:
    return int(round(screen_x - client_rect_screen[0])), int(round(screen_y - client_rect_screen[1]))


def scale_rect_dpi(rect_px: tuple[int, int, int, int], from_dpi: int, to_dpi: int) -> tuple[int, int, int, int]:
    ratio = max(to_dpi, 48) / max(from_dpi, 48)
    x, y, w, h = rect_px
    return (
        int(round(x * ratio)),
        int(round(y * ratio)),
        int(round(w * ratio)),
        int(round(h * ratio)),
    )


def virtual_desktop_from_monitors(monitors: list[MonitorGeometry]) -> tuple[int, int, int, int] | None:
    if not monitors:
        return None
    left = min(m.x for m in monitors)
    top = min(m.y for m in monitors)
    right = max(m.right for m in monitors)
    bottom = max(m.bottom for m in monitors)
    return (left, top, max(1, right - left), max(1, bottom - top))

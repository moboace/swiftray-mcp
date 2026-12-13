from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass, field
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_TOKEN_RE = re.compile(r"([A-Za-z])([-+]?\d*\.?\d+)")
_PIXEL_SIZE_RE = re.compile(r";\s*PIXEL\s+SIZE\s+([-+]?\d*\.?\d+)", re.IGNORECASE)
_D0_RES_MAP = {
    "L": 0.20,
    "M": 0.10,
    "H": 0.05,
    "U": 0.025,
}


@dataclass
class Segment:
    x0: float
    y0: float
    x1: float
    y1: float
    power_s: float
    is_travel: bool
    is_dot: bool = False


@dataclass
class GcodeStats:
    min_x: float | None = None
    max_x: float | None = None
    min_y: float | None = None
    max_y: float | None = None
    max_s: float = 0.0
    burn_distance_mm: float = 0.0
    travel_distance_mm: float = 0.0
    burn_segments: int = 0
    travel_segments: int = 0
    laser_modes: list[str] = field(default_factory=list)
    has_high_speed_raster: bool = False
    high_speed_dots: int = 0
    exceeds_work_area: bool = False
    out_of_bounds_points: int = 0
    warnings: list[str] = field(default_factory=list)

    def update_point(self, x: float, y: float, work_w: float, work_h: float) -> None:
        self.min_x = x if self.min_x is None else min(self.min_x, x)
        self.max_x = x if self.max_x is None else max(self.max_x, x)
        self.min_y = y if self.min_y is None else min(self.min_y, y)
        self.max_y = y if self.max_y is None else max(self.max_y, y)
        eps = 1e-3
        if x < -eps or y < -eps or x > work_w + eps or y > work_h + eps:
            self.exceeds_work_area = True
            self.out_of_bounds_points += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_x_mm": round(self.min_x, 3) if self.min_x is not None else None,
            "max_x_mm": round(self.max_x, 3) if self.max_x is not None else None,
            "min_y_mm": round(self.min_y, 3) if self.min_y is not None else None,
            "max_y_mm": round(self.max_y, 3) if self.max_y is not None else None,
            "max_s": round(self.max_s, 2),
            "burn_distance_mm": round(self.burn_distance_mm, 3),
            "travel_distance_mm": round(self.travel_distance_mm, 3),
            "burn_segments": self.burn_segments,
            "travel_segments": self.travel_segments,
            "laser_modes": self.laser_modes,
            "has_high_speed_raster": self.has_high_speed_raster,
            "high_speed_dots": self.high_speed_dots,
            "exceeds_work_area": self.exceeds_work_area,
            "out_of_bounds_points": self.out_of_bounds_points,
            "warnings": self.warnings,
        }


def parse_gcode(
    gcode: str,
    work_area_width_mm: float = 406.0,
    work_area_height_mm: float = 406.0,
) -> tuple[list[Segment], GcodeStats]:
    segments: list[Segment] = []
    stats = GcodeStats()

    cur_x = 0.0
    cur_y = 0.0
    motion_mode = 0  # 0 = G0, 1 = G1
    absolute_mode = True
    laser_mode = "M5"
    current_s = 0.0
    seen_modes: set[str] = set()

    # Lazervida high-speed raster state (mirrors real firmware behavior:
    # firmware obeys D0R{L,M,H,U} and ignores ';PIXEL SIZE' comments)
    hs_pixel_size = 0.1
    hs_d0_code: str | None = None
    hs_d0_pitch: float | None = None
    hs_armed = False
    hs_bit_count = 0
    hs_words: list[int] = []

    def _handle_pixel_size_comment(comment_text: str) -> None:
        nonlocal hs_pixel_size
        m_px = _PIXEL_SIZE_RE.search(comment_text)
        if not m_px:
            return
        val = float(m_px.group(1))
        if val <= 0:
            return
        if hs_d0_pitch is None:
            hs_pixel_size = val
        elif abs(val - hs_d0_pitch) / hs_d0_pitch > 0.01:
            msg = (
                f"High-speed raster pitch mismatch: D0R{hs_d0_code} uses "
                f"{hs_d0_pitch:g} mm/dot but ';PIXEL SIZE {val:g}' was emitted; "
                f"Lazervida firmware follows D0R{hs_d0_code}."
            )
            if msg not in stats.warnings:
                stats.warnings.append(msg)

    for raw_line in gcode.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith(";"):
            _handle_pixel_size_comment(line)
            continue

        # Strip inline semicolon comments
        if ";" in line:
            comment_part = line[line.index(";") :]
            _handle_pixel_size_comment(comment_part)
            line = line[: line.index(";")].strip()
            if not line:
                continue

        upper = line.upper()

        # Lazervida D0-D5 high-speed raster commands
        if upper.startswith("D0R"):
            stats.has_high_speed_raster = True
            code = upper[3:4]
            if code in _D0_RES_MAP:
                hs_d0_code = code
                hs_d0_pitch = _D0_RES_MAP[code]
                hs_pixel_size = hs_d0_pitch
            continue
        if upper.startswith("D1PC"):
            stats.has_high_speed_raster = True
            try:
                hs_bit_count = int(upper[4:].strip())
            except ValueError:
                hs_bit_count = 0
            hs_words.clear()
            continue
        if upper.startswith("D2W"):
            stats.has_high_speed_raster = True
            hex_str = upper[3:].strip()
            for i in range(0, len(hex_str), 8):
                chunk = hex_str[i : i + 8]
                if len(chunk) == 8:
                    try:
                        hs_words.append(int(chunk, 16))
                    except ValueError:
                        pass
            continue
        if upper.startswith("D3FE"):
            continue
        if upper.startswith("D4PL"):
            hs_armed = True
            continue
        if upper.startswith("D5"):
            hs_armed = False
            hs_words.clear()
            hs_bit_count = 0
            continue

        # Skip GRBL $ system commands
        if line.startswith("$"):
            continue

        tokens = [(m.group(1).upper(), float(m.group(2))) for m in _TOKEN_RE.finditer(line)]
        if not tokens:
            continue

        has_x = False
        has_y = False
        target_x = cur_x
        target_y = cur_y

        for letter, val in tokens:
            if letter == "G":
                g_num = int(round(val))
                if g_num in (0, 1):
                    motion_mode = g_num
                elif g_num == 90:
                    absolute_mode = True
                elif g_num == 91:
                    absolute_mode = False
            elif letter == "M":
                m_num = int(round(val))
                if m_num in (3, 4, 5):
                    laser_mode = f"M{m_num}"
                    if m_num in (3, 4):
                        seen_modes.add(laser_mode)
                    if m_num == 5:
                        current_s = 0.0
            elif letter == "S":
                current_s = val
                stats.max_s = max(stats.max_s, current_s)
            elif letter == "X":
                has_x = True
                target_x = val if absolute_mode else (cur_x + val)
            elif letter == "Y":
                has_y = True
                target_y = val if absolute_mode else (cur_y + val)

        if not (has_x or has_y):
            continue

        dist = math.hypot(target_x - cur_x, target_y - cur_y)
        stats.update_point(cur_x, cur_y, work_area_width_mm, work_area_height_mm)
        stats.update_point(target_x, target_y, work_area_width_mm, work_area_height_mm)

        if hs_armed and dist > 1e-6 and hs_words:
            # Decode 32-bit MSB-first packed raster bits along (cur -> target)
            ux = (target_x - cur_x) / dist
            uy = (target_y - cur_y) / dist
            total_bits = hs_bit_count if hs_bit_count > 0 else len(hs_words) * 32
            total_bits = min(total_bits, len(hs_words) * 32)
            active_power = current_s if current_s > 0 else 100.0

            run_start: int | None = None
            for bit_idx in range(total_bits):
                word = hs_words[bit_idx // 32]
                is_on = bool(word & (0x80000000 >> (bit_idx % 32)))
                if is_on:
                    stats.high_speed_dots += 1
                    if run_start is None:
                        run_start = bit_idx
                elif run_start is not None:
                    d0 = min(dist, run_start * hs_pixel_size)
                    d1 = min(dist, bit_idx * hs_pixel_size)
                    segments.append(
                        Segment(
                            cur_x + ux * d0,
                            cur_y + uy * d0,
                            cur_x + ux * d1,
                            cur_y + uy * d1,
                            active_power,
                            is_travel=False,
                            is_dot=True,
                        )
                    )
                    stats.burn_segments += 1
                    stats.burn_distance_mm += max(0.0, d1 - d0)
                    run_start = None
            if run_start is not None:
                d0 = min(dist, run_start * hs_pixel_size)
                d1 = min(dist, total_bits * hs_pixel_size)
                segments.append(
                    Segment(
                        cur_x + ux * d0,
                        cur_y + uy * d0,
                        cur_x + ux * d1,
                        cur_y + uy * d1,
                        active_power,
                        is_travel=False,
                        is_dot=True,
                    )
                )
                stats.burn_segments += 1
                stats.burn_distance_mm += max(0.0, d1 - d0)

            hs_armed = False
            hs_words.clear()
            hs_bit_count = 0
        else:
            is_burn = (motion_mode == 1) and (laser_mode in ("M3", "M4")) and (current_s > 0.0)
            segments.append(
                Segment(
                    cur_x,
                    cur_y,
                    target_x,
                    target_y,
                    current_s if is_burn else 0.0,
                    is_travel=not is_burn,
                )
            )
            if is_burn:
                stats.burn_segments += 1
                stats.burn_distance_mm += dist
            else:
                stats.travel_segments += 1
                stats.travel_distance_mm += dist

        cur_x = target_x
        cur_y = target_y

    stats.laser_modes = sorted(seen_modes)
    return segments, stats


def render_gcode_preview(
    gcode: str,
    work_area_width_mm: float = 406.0,
    work_area_height_mm: float = 406.0,
    max_size_px: int = 1024,
    s_max: float = 1000.0,
    overlay_canvas_png: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    work_w = max(1.0, float(work_area_width_mm))
    work_h = max(1.0, float(work_area_height_mm))
    max_px = max(256, min(2048, int(max_size_px)))

    segments, stats = parse_gcode(gcode, work_w, work_h)

    scale = max_px / max(work_w, work_h)
    img_w = max(1, int(round(work_w * scale)))
    img_h = max(1, int(round(work_h * scale)))

    if overlay_canvas_png:
        base_img = Image.open(io.BytesIO(overlay_canvas_png)).convert("RGBA").resize((img_w, img_h))
        # Fade background slightly so toolpath stands out clearly
        white_wash = Image.new("RGBA", (img_w, img_h), (255, 255, 255, 110))
        base_img = Image.alpha_composite(base_img, white_wash)
    else:
        base_img = Image.new("RGBA", (img_w, img_h), (255, 255, 255, 255))

    overlay = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()

    # Grid (when not using canvas overlay, or subtle overlay)
    if not overlay_canvas_png:
        step_mm = 50 if max(work_w, work_h) >= 150 else 10
        for xm in range(0, int(work_w) + 1, step_mm):
            px = int(round(xm * scale))
            draw.line([(px, 0), (px, img_h)], fill=(230, 230, 230, 255), width=1)
            if xm > 0:
                draw.text((px + 2, 2), f"{xm}", fill=(120, 120, 120, 255), font=font)
        for ym in range(0, int(work_h) + 1, step_mm):
            py = int(round(ym * scale))
            draw.line([(0, py), (img_w, py)], fill=(230, 230, 230, 255), width=1)
            if ym > 0:
                draw.text((3, py + 2), f"{ym}", fill=(120, 120, 120, 255), font=font)

    def to_px(x_mm: float, y_mm: float) -> tuple[float, float]:
        return x_mm * scale, y_mm * scale

    # Draw travel moves first (thin translucent blue)
    for seg in segments:
        if not seg.is_travel:
            continue
        p0 = to_px(seg.x0, seg.y0)
        p1 = to_px(seg.x1, seg.y1)
        draw.line([p0, p1], fill=(70, 150, 240, 120), width=1)

    # Draw burn moves on top (orange -> deep red scaled by S power)
    denom = max(1.0, float(s_max), stats.max_s)
    for seg in segments:
        if seg.is_travel:
            continue
        p0 = to_px(seg.x0, seg.y0)
        p1 = to_px(seg.x1, seg.y1)
        ratio = max(0.15, min(1.0, seg.power_s / denom))
        red = int(220 + 35 * ratio)
        green = int(140 * (1.0 - ratio))
        color = (red, green, 20, 235)
        draw.line([p0, p1], fill=color, width=2 if not seg.is_dot else 1)

    # Start / End markers
    if segments:
        sx, sy = to_px(segments[0].x0, segments[0].y0)
        ex, ey = to_px(segments[-1].x1, segments[-1].y1)
        draw.ellipse([sx - 4, sy - 4, sx + 4, sy + 4], fill=(0, 180, 70, 230))
        draw.ellipse([ex - 4, ey - 4, ex + 4, ey + 4], fill=(150, 40, 200, 230))

    border_color = (220, 30, 30, 255) if stats.exceeds_work_area else (50, 50, 50, 255)
    draw.rectangle([0, 0, img_w - 1, img_h - 1], outline=border_color, width=2)

    combined = Image.alpha_composite(base_img, overlay).convert("RGB")
    out_buf = io.BytesIO()
    combined.save(out_buf, format="PNG")
    return out_buf.getvalue(), stats.to_dict()

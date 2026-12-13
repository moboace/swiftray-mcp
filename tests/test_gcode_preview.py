from __future__ import annotations

import io
from PIL import Image

from swiftray_mcp.gcode_preview import parse_gcode, render_gcode_preview


def test_standard_grbl_and_out_of_bounds():
    gcode = "\n".join([
        "$H",
        "G90",
        "M4S0",
        "G0 X10.0 Y10.0",
        "G1 F1200 X60.0 Y10.0 S500",
        "G1 X60.0 Y60.0",
        "G91",
        "G1 X-50.0 Y0.0",
        "G90",
        "G0 X420.0 Y10.0",  # out of 406x406 bounds
        "M5",
    ])
    segments, stats = parse_gcode(gcode, 406.0, 406.0)
    assert len(segments) == 5
    assert stats.burn_segments == 3
    assert stats.travel_segments == 2
    assert stats.max_s == 500.0
    assert stats.laser_modes == ["M4"]
    assert stats.exceeds_work_area is True
    assert round(stats.burn_distance_mm, 2) == 150.0

    png_bytes, summary = render_gcode_preview(gcode, 406.0, 406.0, max_size_px=512)
    assert summary["exceeds_work_area"] is True
    img = Image.open(io.BytesIO(png_bytes))
    assert img.size == (512, 512)


def test_lazervida_high_speed_d0_d5_raster():
    # 8 bits: 11110000 -> 0xF0000000 in 32-bit MSB-first word
    gcode = "\n".join([
        "G90",
        "M4S0",
        "D0RM",
        ";PIXEL SIZE 0.1",
        "G0 X20.0 Y30.0",
        "D1PC32",
        "D2WF0000000",
        "D3FE",
        "D4PL",
        "G1 F6000 X23.2 Y30.0 S400",
        "D5",
        "M5",
    ])
    segments, stats = parse_gcode(gcode, 406.0, 406.0)
    assert stats.has_high_speed_raster is True
    assert stats.high_speed_dots == 4
    assert stats.burn_segments == 1
    assert abs(stats.burn_distance_mm - 0.4) < 1e-4

    png_bytes, summary = render_gcode_preview(gcode, 406.0, 406.0, max_size_px=512)
    assert summary["has_high_speed_raster"] is True
    assert summary["high_speed_dots"] == 4
    assert summary["warnings"] == []
    img = Image.open(io.BytesIO(png_bytes))
    assert img.size == (512, 512)


def test_lazervida_d0r_pitch_mismatch_follows_firmware_and_warns():
    # Regression test: D0RH (0.05 mm/dot) paired with ';PIXEL SIZE 0.0984252'
    # must follow real firmware D0RH pitch (0.05 mm) and emit a warning.
    gcode = "\n".join([
        "G90",
        "M4S0",
        "D0RH",
        ";PIXEL SIZE 0.0984252",
        "G0 X20.0 Y30.0",
        "D1PC32",
        "D2WF0000000",
        "D3FE",
        "D4PL",
        "G1 F9000 X23.2 Y30.0 S350",
        "D5",
        "M5",
    ])
    segments, stats = parse_gcode(gcode, 406.0, 406.0)
    assert stats.high_speed_dots == 4
    # 4 dots at D0RH (0.05 mm/dot) = 0.20 mm, not 4 * 0.0984252 mm
    assert abs(stats.burn_distance_mm - 0.2) < 1e-4
    assert len(stats.warnings) == 1
    assert "D0RH" in stats.warnings[0]
    assert "0.0984252" in stats.warnings[0]


def test_canvas_overlay_blend():
    canvas_img = Image.new("RGB", (256, 256), (240, 240, 240))
    buf = io.BytesIO()
    canvas_img.save(buf, format="PNG")

    gcode = "G90\nM4S0\nG0 X10 Y10\nG1 F1000 X100 Y100 S800\nM5\n"
    png_bytes, summary = render_gcode_preview(
        gcode,
        work_area_width_mm=200.0,
        work_area_height_mm=200.0,
        max_size_px=256,
        overlay_canvas_png=buf.getvalue(),
    )
    assert summary["burn_segments"] == 1
    img = Image.open(io.BytesIO(png_bytes))
    assert img.size == (256, 256)

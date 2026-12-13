from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import CallToolResult, TextContent

from swiftray_mcp.bridge_client import SwiftrayBridgeClient
from swiftray_mcp.gcode_preview import render_gcode_preview


def create_mcp_server(
    bridge_client: SwiftrayBridgeClient | None = None,
) -> MCPServer:
    client = bridge_client or SwiftrayBridgeClient()
    mcp = MCPServer(
        name="swiftray",
        instructions=(
            "Control Swiftray canvas layout, layers, and G-code export for GRBL/Lazervida laser machines. "
            "All coordinates are in millimeters (mm). "
            "Phase 1 is strictly read-only on hardware: NEVER attempt to fire the laser or move motors.\n\n"
            "Cut vs Engrave conventions in Swiftray:\n"
            "- Fill Engrave (面雕刻): type='fill', high speed (80-200 mm/s), low/medium power (15-45%), repeat=1, optional fill_interval (mm) and fill_angle (deg). Bitmaps always raster-engrave.\n"
            "- Line Score / Outline Engrave (劃線/淺雕): type='line', medium speed (30-80 mm/s), low/medium power (20-45%), repeat=1.\n"
            "- Cut (切割): type='line', low speed (3-10 mm/s), high power (85-100%), repeat=1..3.\n"
            "- Fill + Line (填滿+描邊): type='fill_line'.\n"
            "- Layer Execution Order: ToolpathExporter processes doc.layers() in reverse order (last item executes FIRST). "
            "In manage_layer(action='reorder', order=[...]), place the Cut layer at index 0 (executes LAST) and Engrave/Fill layers at the end (execute FIRST) so items are engraved before being cut free."
        ),
    )

    # ---- MCP Resources ----

    @mcp.resource("swiftray://machine/info")
    async def machine_info_resource() -> str:
        res = await client.call("machine.getInfo")
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.resource("swiftray://machine/presets")
    async def machine_presets_resource() -> str:
        res = await client.call("machine.getPresets")
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.resource("swiftray://canvas/state")
    async def canvas_state_resource() -> str:
        res = await client.call("canvas.getState")
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.resource("swiftray://canvas/preview.png", mime_type="image/png")
    async def canvas_preview_resource() -> bytes:
        res = await client.call("canvas.renderPreview", {"include_grid": True, "max_size_px": 1024})
        return base64.b64decode(res["png_base64"])

    # ---- MCP Tools (20 tools) ----

    @mcp.tool()
    async def get_machine_info() -> dict[str, Any]:
        """Get read-only machine profile, workspace dimensions (mm), Lazervida high-speed mode, and rotary state."""
        info = await client.call("machine.getInfo")
        presets = await client.call("machine.getPresets")
        return {
            "machine": info,
            "presets_summary": {
                "active_preset_index": presets.get("active_preset_index"),
                "active_param_index": presets.get("active_param_index"),
                "preset_count": len(presets.get("presets", [])),
                "presets": presets.get("presets", []),
            },
        }

    @mcp.tool()
    async def get_canvas_state() -> dict[str, Any]:
        """Get current Swiftray document dimensions (mm), DPI, layers, and all shapes with UUIDs and bounding boxes."""
        return await client.call("canvas.getState")

    @mcp.tool()
    async def get_canvas_preview(
        include_grid: bool = True,
        max_size_px: int = 1024,
    ) -> CallToolResult:
        """Render an offscreen PNG snapshot of the current Swiftray canvas (with optional mm grid) for visual inspection."""
        res = await client.call(
            "canvas.renderPreview",
            {"include_grid": include_grid, "max_size_px": max_size_px},
        )
        png_bytes = base64.b64decode(res["png_base64"])
        summary = {
            "width_px": res.get("width_px"),
            "height_px": res.get("height_px"),
            "width_mm": res.get("width_mm"),
            "height_mm": res.get("height_mm"),
            "scale_px_per_mm": res.get("scale_px_per_mm"),
        }
        return CallToolResult(
            content=[
                Image(data=png_bytes, format="png").to_image_content(),
                TextContent(type="text", text=json.dumps(summary, ensure_ascii=False)),
            ]
        )

    @mcp.tool()
    async def import_file(
        file_path: str,
        layer_mode: Literal["by_layers", "by_colors", "single_layer"] = "by_colors",
    ) -> dict[str, Any]:
        """Import a local SVG, DXF, PDF, AI, PNG, JPG, or BMP file onto the Swiftray canvas without modal dialogs."""
        return await client.call(
            "canvas.importFile",
            {"file_path": file_path, "layer_mode": layer_mode},
        )

    @mcp.tool()
    async def import_svg_string(
        svg_content: str,
        layer_mode: Literal["by_layers", "by_colors", "single_layer"] = "by_colors",
    ) -> dict[str, Any]:
        """Import raw SVG XML content directly onto the Swiftray canvas."""
        return await client.call(
            "canvas.importSvgData",
            {"svg_content": svg_content, "layer_mode": layer_mode},
        )

    @mcp.tool()
    async def add_text(
        text: str,
        x_mm: float = 10.0,
        y_mm: float = 10.0,
        font_family: str = "Tahoma",
        point_size: int = 72,
        line_height: float = 1.2,
        layer_id: str | None = None,
    ) -> dict[str, Any]:
        """Add a TextShape at (x_mm, y_mm) top-left position on the target or active layer."""
        params: dict[str, Any] = {
            "text": text,
            "x_mm": x_mm,
            "y_mm": y_mm,
            "font_family": font_family,
            "point_size": point_size,
            "line_height": line_height,
        }
        if layer_id:
            params["layer_id"] = layer_id
        return await client.call("canvas.addText", params)

    @mcp.tool()
    async def add_primitive(
        kind: Literal["rect", "circle", "ellipse", "line", "polygon"],
        x_mm: float = 10.0,
        y_mm: float = 10.0,
        width_mm: float = 50.0,
        height_mm: float = 50.0,
        radius_mm: float | None = None,
        corner_radius_mm: float = 0.0,
        sides: int = 6,
        x2_mm: float | None = None,
        y2_mm: float | None = None,
        layer_id: str | None = None,
    ) -> dict[str, Any]:
        """Add a vector primitive (rect, circle, ellipse, line, or polygon) in millimeters."""
        params: dict[str, Any] = {
            "kind": kind,
            "x_mm": x_mm,
            "y_mm": y_mm,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "corner_radius_mm": corner_radius_mm,
            "sides": sides,
        }
        if radius_mm is not None:
            params["radius_mm"] = radius_mm
        if x2_mm is not None:
            params["x2_mm"] = x2_mm
        if y2_mm is not None:
            params["y2_mm"] = y2_mm
        if layer_id:
            params["layer_id"] = layer_id
        return await client.call("canvas.addPrimitive", params)

    @mcp.tool()
    async def transform_shapes(
        shape_ids: list[str],
        x_mm: float | None = None,
        y_mm: float | None = None,
        width_mm: float | None = None,
        height_mm: float | None = None,
        rotation_deg: float | None = None,
        dx_mm: float = 0.0,
        dy_mm: float = 0.0,
        keep_aspect: bool = True,
    ) -> dict[str, Any]:
        """Move, resize, or rotate one or more shapes in millimeters as a single undoable step."""
        params: dict[str, Any] = {
            "shape_ids": shape_ids,
            "dx_mm": dx_mm,
            "dy_mm": dy_mm,
            "keep_aspect": keep_aspect,
        }
        if x_mm is not None:
            params["x_mm"] = x_mm
        if y_mm is not None:
            params["y_mm"] = y_mm
        if width_mm is not None:
            params["width_mm"] = width_mm
        if height_mm is not None:
            params["height_mm"] = height_mm
        if rotation_deg is not None:
            params["rotation_deg"] = rotation_deg
        return await client.call("canvas.transformShapes", params)

    @mcp.tool()
    async def align_or_flip_shapes(
        shape_ids: list[str],
        action: Literal["left", "h_center", "right", "top", "v_center", "bottom", "h_flip", "v_flip"],
    ) -> dict[str, Any]:
        """Align or flip the selected shapes using Swiftray's native alignment controls."""
        return await client.call(
            "canvas.alignShapes",
            {"shape_ids": shape_ids, "action": action},
        )

    @mcp.tool()
    async def group_shapes(
        shape_ids: list[str],
        ungroup: bool = False,
    ) -> dict[str, Any]:
        """Group multiple shapes together, or ungroup existing GroupShapes when ungroup=True."""
        method = "canvas.ungroupShapes" if ungroup else "canvas.groupShapes"
        return await client.call(method, {"shape_ids": shape_ids})

    @mcp.tool()
    async def delete_shapes(
        shape_ids: list[str] | None = None,
        clear_all: bool = False,
    ) -> dict[str, Any]:
        """Delete specific shapes by ID, or clear the entire canvas when clear_all=True (undoable)."""
        if clear_all:
            return await client.call("canvas.clear", {})
        return await client.call("canvas.deleteShapes", {"shape_ids": shape_ids or []})

    @mcp.tool()
    async def trace_bitmap(
        shape_id: str,
        threshold: int = 128,
        cutoff: int = 0,
        ignore_area: int = 2,
        smoothness: float = 1.0,
        optimize: float = 0.2,
        delete_original: bool = False,
    ) -> dict[str, Any]:
        """Trace a BitmapShape into vector contours via QxPotrace without modal dialogs."""
        return await client.call(
            "canvas.imageTrace",
            {
                "shape_id": shape_id,
                "threshold": threshold,
                "cutoff": cutoff,
                "ignore_area": ignore_area,
                "smoothness": smoothness,
                "optimize": optimize,
                "delete_original": delete_original,
            },
        )

    @mcp.tool()
    async def process_bitmap(
        shape_id: str,
        operation: Literal["invert", "sharpen", "set_dither"],
        sharpness: int = 2,
        radius: int = 2,
        gradient: bool | None = None,
        threshold: int | None = None,
        pwm: bool | None = None,
    ) -> dict[str, Any]:
        """Invert, sharpen (OpenCV unsharp mask), or configure dithering/threshold parameters on a BitmapShape."""
        params: dict[str, Any] = {
            "shape_id": shape_id,
            "operation": operation,
            "sharpness": sharpness,
            "radius": radius,
        }
        if gradient is not None:
            params["gradient"] = gradient
        if threshold is not None:
            params["threshold"] = threshold
        if pwm is not None:
            params["pwm"] = pwm
        return await client.call("canvas.imageProcess", params)

    @mcp.tool()
    async def manage_layer(
        action: Literal["create", "update", "delete", "set_active", "reorder"],
        layer_id: str | None = None,
        name: str | None = None,
        color: str | None = None,
        type: Literal["line", "fill", "fill_line"] | None = None,
        power: float | None = None,
        speed: float | None = None,
        repeat: int | None = None,
        x_backlash: float | None = None,
        fill_interval: float | None = None,
        fill_angle: float | None = None,
        visible: bool | None = None,
        locked: bool | None = None,
        order: list[str] | None = None,
    ) -> dict[str, Any]:
        """Create, update, delete, activate, or reorder layers.

        Cut vs Engrave guide:
        - Fill Engrave (面雕刻): type='fill', high speed (80-200 mm/s), low/medium power (15-45%), repeat=1.
        - Line Score (劃線/淺雕): type='line', medium speed (30-80 mm/s), low/medium power (20-45%), repeat=1.
        - Cut (切割): type='line', low speed (3-10 mm/s), high power (85-100%), repeat=1..3.
        - Order: ToolpathExporter runs doc.layers() in reverse order (last executes first), so put Cut at order[0] to cut last.
        """
        if action == "create":
            p: dict[str, Any] = {}
            if name is not None: p["name"] = name
            if color is not None: p["color"] = color
            if type is not None: p["type"] = type
            if power is not None: p["power"] = power
            if speed is not None: p["speed"] = speed
            if repeat is not None: p["repeat"] = repeat
            if x_backlash is not None: p["x_backlash"] = x_backlash
            if fill_interval is not None: p["fill_interval"] = fill_interval
            if fill_angle is not None: p["fill_angle"] = fill_angle
            if visible is not None: p["visible"] = visible
            if locked is not None: p["locked"] = locked
            return await client.call("layer.create", p)
        if action == "update":
            p = {"layer_id": layer_id or ""}
            if name is not None: p["name"] = name
            if color is not None: p["color"] = color
            if type is not None: p["type"] = type
            if power is not None: p["power"] = power
            if speed is not None: p["speed"] = speed
            if repeat is not None: p["repeat"] = repeat
            if x_backlash is not None: p["x_backlash"] = x_backlash
            if fill_interval is not None: p["fill_interval"] = fill_interval
            if fill_angle is not None: p["fill_angle"] = fill_angle
            if visible is not None: p["visible"] = visible
            if locked is not None: p["locked"] = locked
            return await client.call("layer.update", p)
        if action == "delete":
            return await client.call("layer.delete", {"layer_id": layer_id or ""})
        if action == "set_active":
            return await client.call("layer.setActive", {"layer_id": layer_id or ""})
        return await client.call("layer.reorder", {"order": order or []})

    @mcp.tool()
    async def move_shapes_to_layer(
        shape_ids: list[str],
        target_layer_id: str,
    ) -> dict[str, Any]:
        """Move shapes from their current layer into target_layer_id (undoable)."""
        return await client.call(
            "layer.moveShapes",
            {"shape_ids": shape_ids, "target_layer_id": target_layer_id},
        )

    @mcp.tool()
    async def divide_shapes_by_color(layer_id: str | None = None) -> dict[str, Any]:
        """Split shapes into separate layers grouped by color."""
        params: dict[str, Any] = {}
        if layer_id:
            params["layer_id"] = layer_id
        return await client.call("layer.divideByColor", params)

    @mcp.tool()
    async def check_workspace_bounds() -> dict[str, Any]:
        """Check whether all visible shapes fit within the active machine workspace boundaries."""
        return await client.call("cam.checkBounds")

    @mcp.tool()
    async def export_gcode(
        output_path: str | None = None,
        dpi: float | None = None,
        return_content: bool = False,
        sync_to_panel: bool = True,
        max_preview_lines: int = 40,
    ) -> dict[str, Any]:
        """Generate GRBL/Lazervida G-code without modal dialogs (NEVER transmits to hardware)."""
        params: dict[str, Any] = {
            "return_content": return_content,
            "sync_to_panel": sync_to_panel,
            "max_preview_lines": max_preview_lines,
        }
        if output_path is not None:
            params["output_path"] = output_path
        if dpi is not None:
            params["dpi"] = dpi
        return await client.call("cam.exportGcode", params)

    @mcp.tool()
    async def preview_gcode(
        gcode: str | None = None,
        gcode_path: str | None = None,
        work_area_width_mm: float | None = None,
        work_area_height_mm: float | None = None,
        overlay_canvas_preview: bool = False,
        max_size_px: int = 1024,
        save_png_path: str | None = None,
    ) -> CallToolResult:
        """Visually render final GRBL + Lazervida (D0-D5 high-speed raster) G-code into a color-coded PNG and path stats."""
        if not gcode:
            if gcode_path:
                gcode = Path(gcode_path).read_text(encoding="utf-8", errors="replace")
            else:
                exported = await client.call(
                    "cam.exportGcode",
                    {"return_content": True, "sync_to_panel": False},
                )
                gcode = exported.get("gcode", "")

        if work_area_width_mm is None or work_area_height_mm is None:
            try:
                state = await client.call("canvas.getState")
                work_area_width_mm = work_area_width_mm or float(state.get("width_mm", 406.0))
                work_area_height_mm = work_area_height_mm or float(state.get("height_mm", 406.0))
            except Exception:
                work_area_width_mm = work_area_width_mm or 406.0
                work_area_height_mm = work_area_height_mm or 406.0

        overlay_png: bytes | None = None
        if overlay_canvas_preview:
            prev = await client.call(
                "canvas.renderPreview",
                {"include_grid": True, "max_size_px": max_size_px},
            )
            overlay_png = base64.b64decode(prev["png_base64"])

        png_bytes, stats = render_gcode_preview(
            gcode=gcode,
            work_area_width_mm=work_area_width_mm,
            work_area_height_mm=work_area_height_mm,
            max_size_px=max_size_px,
            overlay_canvas_png=overlay_png,
        )
        if save_png_path:
            Path(save_png_path).write_bytes(png_bytes)
            stats["saved_png_path"] = save_png_path

        return CallToolResult(
            content=[
                Image(data=png_bytes, format="png").to_image_content(),
                TextContent(type="text", text=json.dumps(stats, ensure_ascii=False)),
            ]
        )

    @mcp.tool()
    async def undo_redo(
        action: Literal["undo", "redo"],
        steps: int = 1,
    ) -> dict[str, Any]:
        """Undo or redo canvas/layer changes in Swiftray's native undo stack."""
        method = "canvas.undo" if action == "undo" else "canvas.redo"
        res = await client.call(method, {"steps": steps})
        state = await client.call("canvas.getState")
        return {
            **res,
            "total_shapes": state.get("total_shapes"),
            "layer_count": len(state.get("layers", [])),
        }

    @mcp.tool()
    async def save_project(output_path: str) -> dict[str, Any]:
        """Save the active Swiftray document (layers, shapes, parameters, bitmaps) as a native .bb file."""
        return await client.call("document.save", {"output_path": output_path})

    @mcp.tool()
    async def open_project(file_path: str) -> dict[str, Any]:
        """Load a native Swiftray .bb scene file onto the canvas."""
        return await client.call("document.open", {"file_path": file_path})

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="Swiftray MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default=os.environ.get("SWIFTRAY_MCP_TRANSPORT", "stdio"),
        help="MCP transport mode (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host for streamable-http")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port for streamable-http")
    args = parser.parse_args()

    mcp = create_mcp_server()
    if args.transport == "streamable-http":
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

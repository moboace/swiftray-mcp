from __future__ import annotations

import base64
import copy
import io
import json
import math
import re
import threading
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw


@dataclass
class MockShape:
    shape_id: str
    shape_type: str
    layer_id: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    rotation_deg: float = 0.0
    text: str = ""
    font_family: str = "Tahoma"
    point_size: int = 72
    color: str = "#333333"
    gradient: bool = True
    thrsh_brightness: int = 128
    pwm: bool = False
    children_ids: list[str] = field(default_factory=list)


@dataclass
class MockLayer:
    layer_id: str
    name: str
    color: str = "#333333"
    layer_type: str = "line"
    power: float = 30.0
    speed: float = 20.0
    repeat: int = 1
    x_backlash: float = 0.0
    fill_interval: float = 0.1
    fill_angle: float = 0.0
    visible: bool = True
    locked: bool = False


class MockSwiftrayState:
    def __init__(self) -> None:
        self.width_mm = 406.0
        self.height_mm = 406.0
        self.dpi = 250.0
        self.path_sort = 1
        l1 = MockLayer(layer_id="lyr_default1", name="Layer 1", color="#333333")
        self.layers: list[MockLayer] = [l1]
        self.shapes: dict[str, MockShape] = {}
        self.active_layer_id = l1.layer_id
        self.undo_stack: list[tuple[list[MockLayer], dict[str, MockShape], str, float]] = []
        self.redo_stack: list[tuple[list[MockLayer], dict[str, MockShape], str, float]] = []

    def _snapshot(self) -> tuple[list[MockLayer], dict[str, MockShape], str, float]:
        return (
            copy.deepcopy(self.layers),
            copy.deepcopy(self.shapes),
            self.active_layer_id,
            self.dpi,
        )

    def _push_undo(self) -> None:
        self.undo_stack.append(self._snapshot())
        self.redo_stack.clear()

    def _layer_by_id(self, layer_id: str) -> MockLayer | None:
        for l in self.layers:
            if l.layer_id == layer_id:
                return l
        return None

    def _shape_json(self, s: MockShape) -> dict[str, Any]:
        lyr = self._layer_by_id(s.layer_id)
        out: dict[str, Any] = {
            "shape_id": s.shape_id,
            "type": s.shape_type,
            "bbox_mm": {
                "x": s.x_mm,
                "y": s.y_mm,
                "width": s.width_mm,
                "height": s.height_mm,
            },
            "rotation_deg": s.rotation_deg,
            "selected": False,
            "filled": lyr.layer_type != "line" if lyr else False,
            "layer_id": s.layer_id,
            "layer_name": lyr.name if lyr else "",
        }
        if s.shape_type == "text":
            out["text"] = s.text
            out["font_family"] = s.font_family
            out["point_size"] = s.point_size
        elif s.shape_type == "bitmap":
            out["image_width_px"] = 100
            out["image_height_px"] = 100
            out["gradient"] = s.gradient
            out["thrsh_brightness"] = s.thrsh_brightness
            out["pwm"] = s.pwm
        elif s.shape_type == "group":
            out["children_ids"] = list(s.children_ids)
        return out

    def _layer_json(self, l: MockLayer, include_shapes: bool) -> dict[str, Any]:
        shapes = [s for s in self.shapes.values() if s.layer_id == l.layer_id]
        out: dict[str, Any] = {
            "layer_id": l.layer_id,
            "name": l.name,
            "color": l.color,
            "type": l.layer_type,
            "power": l.power,
            "speed": l.speed,
            "repeat": l.repeat,
            "x_backlash": l.x_backlash,
            "visible": l.visible,
            "locked": l.locked,
            "fill_interval": l.fill_interval,
            "fill_angle": l.fill_angle,
            "shape_count": len(shapes),
        }
        if include_shapes:
            out["shapes"] = [self._shape_json(s) for s in shapes]
        return out

    def dispatch(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, tuple[int, str] | None]:
        if method == "system.ping":
            return {"ok": True, "swiftray_version": "1.5.2-mock", "bridge_protocol_version": "1.0.0", "canvas_ready": True}, None

        if method == "machine.getInfo":
            return {
                "machine_index": 0,
                "name": "Lazervida",
                "brand": "FLUX",
                "model": "Lazervida",
                "board_type": "GRBL_2020",
                "origin": "rear_left",
                "width_mm": 406,
                "height_mm": 406,
                "working_range_width_mm": 406,
                "working_range_height_mm": 406,
                "travel_speed_mm_s": 100.0,
                "is_high_speed_mode": True,
                "start_with_home": True,
                "job_origin": 0,
                "start_from": 0,
                "rotary_mode": False,
                "rotary_axis": "Y",
                "rotary_mirror_mode": False,
                "rotary_scale": 1.0,
                "rotary_circumference_mm": 100.0,
                "rotary_name": "Default Rotary",
            }, None

        if method == "machine.getPresets":
            return {
                "active_preset_index": 0,
                "active_param_index": 0,
                "presets": [
                    {
                        "preset_index": 0,
                        "name": "Lazervida 10W",
                        "framing_power": 2.0,
                        "pulse_power": 30.0,
                        "params": [
                            {"param_index": 0, "name": "3mm Wood Cut", "power": 100.0, "speed": 6.0, "repeat": 1},
                            {"param_index": 1, "name": "Wood Engrave", "power": 40.0, "speed": 150.0, "repeat": 1},
                        ],
                    }
                ],
            }, None

        if method == "canvas.getState":
            active = self._layer_by_id(self.active_layer_id)
            return {
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "dpi": self.dpi,
                "dpmm": self.dpi / 25.0,
                "active_layer_id": self.active_layer_id,
                "active_layer_name": active.name if active else "",
                "total_shapes": len(self.shapes),
                "layers": [self._layer_json(l, True) for l in self.layers],
            }, None

        if method == "canvas.renderPreview":
            max_px = max(128, min(2048, int(params.get("max_size_px", 1024))))
            scale = max_px / max(self.width_mm, self.height_mm)
            iw = int(round(self.width_mm * scale))
            ih = int(round(self.height_mm * scale))
            img = Image.new("RGB", (iw, ih), (255, 255, 255))
            draw = ImageDraw.Draw(img)
            for s in self.shapes.values():
                lyr = self._layer_by_id(s.layer_id)
                if lyr and not lyr.visible:
                    continue
                x0, y0 = s.x_mm * scale, s.y_mm * scale
                x1, y1 = (s.x_mm + s.width_mm) * scale, (s.y_mm + s.height_mm) * scale
                draw.rectangle([x0, y0, x1, y1], outline=(40, 40, 200), width=2)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return {
                "png_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
                "width_px": iw,
                "height_px": ih,
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
                "scale_px_per_mm": scale,
            }, None

        if method == "canvas.addPrimitive":
            self._push_undo()
            lid = params.get("layer_id") or self.active_layer_id
            if not self._layer_by_id(lid):
                return None, (-32001, "Layer not found")
            sid = "shp_" + uuid.uuid4().hex[:12]
            kind = str(params.get("kind", "rect")).lower()
            r = params.get("radius_mm")
            w = float(params.get("width_mm", 50.0)) if r is None else float(r) * 2.0
            h = float(params.get("height_mm", 50.0)) if r is None else float(r) * 2.0
            s = MockShape(
                shape_id=sid,
                shape_type="path",
                layer_id=lid,
                x_mm=float(params.get("x_mm", 10.0)),
                y_mm=float(params.get("y_mm", 10.0)),
                width_mm=w,
                height_mm=h,
            )
            self.shapes[sid] = s
            return self._shape_json(s), None

        if method == "canvas.addText":
            self._push_undo()
            lid = params.get("layer_id") or self.active_layer_id
            if not self._layer_by_id(lid):
                return None, (-32001, "Layer not found")
            sid = "shp_" + uuid.uuid4().hex[:12]
            s = MockShape(
                shape_id=sid,
                shape_type="text",
                layer_id=lid,
                x_mm=float(params.get("x_mm", 10.0)),
                y_mm=float(params.get("y_mm", 10.0)),
                width_mm=max(10.0, len(str(params.get("text", ""))) * 4.0),
                height_mm=12.0,
                text=str(params.get("text", "")),
                font_family=str(params.get("font_family", "Tahoma")),
                point_size=int(params.get("point_size", 72)),
            )
            self.shapes[sid] = s
            return self._shape_json(s), None

        if method in ("canvas.importSvgData", "canvas.importFile"):
            self._push_undo()
            if method == "canvas.importFile":
                fp = str(params.get("file_path", ""))
                if not fp:
                    return None, (-32602, "Missing file_path")
                if fp.lower().endswith((".png", ".jpg", ".jpeg", ".bmp")):
                    sid = "shp_" + uuid.uuid4().hex[:12]
                    s = MockShape(sid, "bitmap", self.active_layer_id, 0.0, 0.0, 50.0, 50.0)
                    self.shapes[sid] = s
                    return {"imported_layers": [], "imported_shapes": [self._shape_json(s)], "shape_count": 1}, None
                with open(fp, "r", encoding="utf-8") as fh:
                    svg_text = fh.read()
            else:
                svg_text = str(params.get("svg_content", ""))
            try:
                root = ET.fromstring(svg_text)
            except ET.ParseError as exc:
                return None, (-32003, f"Invalid SVG: {exc}")
            imported_shapes: list[dict[str, Any]] = []
            for elem in root.iter():
                tag = elem.tag.split("}")[-1]
                if tag in ("rect", "circle", "path", "ellipse"):
                    sid = "shp_" + uuid.uuid4().hex[:12]
                    color = elem.attrib.get("stroke", "#000000")
                    if color == "none":
                        color = elem.attrib.get("fill", "#000000")
                    s = MockShape(sid, "path", self.active_layer_id, 10.0, 10.0, 20.0, 20.0, color=color)
                    self.shapes[sid] = s
                    imported_shapes.append(self._shape_json(s))
            return {"imported_layers": [], "imported_shapes": imported_shapes, "shape_count": len(imported_shapes)}, None

        if method == "canvas.transformShapes":
            self._push_undo()
            out = []
            for sid in params.get("shape_ids", []):
                s = self.shapes.get(sid)
                if not s:
                    return None, (-32001, f"Shape not found: {sid}")
                if "x_mm" in params:
                    s.x_mm = float(params["x_mm"])
                else:
                    s.x_mm += float(params.get("dx_mm", 0.0))
                if "y_mm" in params:
                    s.y_mm = float(params["y_mm"])
                else:
                    s.y_mm += float(params.get("dy_mm", 0.0))
                if "width_mm" in params:
                    s.width_mm = float(params["width_mm"])
                if "height_mm" in params:
                    s.height_mm = float(params["height_mm"])
                if "rotation_deg" in params:
                    s.rotation_deg = float(params["rotation_deg"])
                out.append(self._shape_json(s))
            return {"shapes": out}, None

        if method == "canvas.alignShapes":
            self._push_undo()
            ids = params.get("shape_ids", [])
            targets = [self.shapes[sid] for sid in ids if sid in self.shapes]
            if not targets:
                return None, (-32001, "No shapes found")
            act = params.get("action", "left")
            if act == "left":
                min_x = min(s.x_mm for s in targets)
                for s in targets:
                    s.x_mm = min_x
            elif act == "top":
                min_y = min(s.y_mm for s in targets)
                for s in targets:
                    s.y_mm = min_y
            return {"shapes": [self._shape_json(s) for s in targets]}, None

        if method == "canvas.groupShapes":
            self._push_undo()
            ids = list(params.get("shape_ids", []))
            gid = "shp_" + uuid.uuid4().hex[:12]
            children = [self.shapes.pop(sid) for sid in ids if sid in self.shapes]
            g = MockShape(gid, "group", self.active_layer_id, 10.0, 10.0, 40.0, 40.0, children_ids=[c.shape_id for c in children])
            self.shapes[gid] = g
            return {"shapes": [self._shape_json(g)]}, None

        if method == "canvas.ungroupShapes":
            self._push_undo()
            out = []
            for gid in params.get("shape_ids", []):
                g = self.shapes.pop(gid, None)
                if not g or g.shape_type != "group":
                    return None, (-32602, f"Not a group: {gid}")
                for cid in g.children_ids:
                    s = MockShape(cid, "path", g.layer_id, g.x_mm, g.y_mm, 20.0, 20.0)
                    self.shapes[cid] = s
                    out.append(self._shape_json(s))
            return {"shapes": out}, None

        if method == "canvas.deleteShapes":
            self._push_undo()
            deleted = 0
            for sid in params.get("shape_ids", []):
                if sid in self.shapes:
                    del self.shapes[sid]
                    deleted += 1
            return {"deleted_count": deleted}, None

        if method == "canvas.clear":
            self._push_undo()
            cnt = len(self.shapes)
            self.shapes.clear()
            return {"deleted_count": cnt}, None

        if method == "canvas.imageTrace":
            self._push_undo()
            sid = params.get("shape_id", "")
            src = self.shapes.get(sid)
            if not src or src.shape_type != "bitmap":
                return None, (-32001, "Bitmap not found")
            new_id = "shp_" + uuid.uuid4().hex[:12]
            ns = MockShape(new_id, "path", src.layer_id, src.x_mm, src.y_mm, src.width_mm, src.height_mm)
            self.shapes[new_id] = ns
            if params.get("delete_original"):
                del self.shapes[sid]
            res = self._shape_json(ns)
            res["element_count"] = 24
            return res, None

        if method == "canvas.imageProcess":
            self._push_undo()
            sid = params.get("shape_id", "")
            src = self.shapes.get(sid)
            if not src or src.shape_type != "bitmap":
                return None, (-32001, "Bitmap not found")
            if "gradient" in params:
                src.gradient = bool(params["gradient"])
            if "threshold" in params:
                src.thrsh_brightness = int(params["threshold"])
            if "pwm" in params:
                src.pwm = bool(params["pwm"])
            return self._shape_json(src), None

        if method == "canvas.undo":
            steps = int(params.get("steps", 1))
            done = 0
            for _ in range(steps):
                if not self.undo_stack:
                    break
                self.redo_stack.append(self._snapshot())
                self.layers, self.shapes, self.active_layer_id, self.dpi = self.undo_stack.pop()
                done += 1
            return {"steps_executed": done}, None

        if method == "canvas.redo":
            steps = int(params.get("steps", 1))
            done = 0
            for _ in range(steps):
                if not self.redo_stack:
                    break
                self.undo_stack.append(self._snapshot())
                self.layers, self.shapes, self.active_layer_id, self.dpi = self.redo_stack.pop()
                done += 1
            return {"steps_executed": done}, None

        if method == "layer.create":
            self._push_undo()
            lid = "lyr_" + uuid.uuid4().hex[:12]
            l = MockLayer(
                layer_id=lid,
                name=str(params.get("name", f"Layer {len(self.layers)+1}")),
                color=str(params.get("color", "#3F51B5")),
                layer_type=str(params.get("type", "line")),
                power=float(params.get("power", 30.0)),
                speed=float(params.get("speed", 20.0)),
                repeat=int(params.get("repeat", 1)),
            )
            self.layers.append(l)
            self.active_layer_id = lid
            return self._layer_json(l, False), None

        if method == "layer.update":
            self._push_undo()
            l = self._layer_by_id(str(params.get("layer_id", "")))
            if not l:
                return None, (-32001, "Layer not found")
            for k in ("name", "color", "power", "speed", "repeat", "x_backlash", "visible", "locked", "fill_interval", "fill_angle"):
                if k in params:
                    setattr(l, k, params[k])
            if "type" in params:
                l.layer_type = str(params["type"])
            return self._layer_json(l, False), None

        if method == "layer.delete":
            if len(self.layers) <= 1:
                return None, (-32002, "Cannot delete last layer")
            self._push_undo()
            lid = str(params.get("layer_id", ""))
            self.layers = [l for l in self.layers if l.layer_id != lid]
            self.active_layer_id = self.layers[-1].layer_id
            return {"deleted_layer_id": lid}, None

        if method == "layer.setActive":
            lid = str(params.get("layer_id", ""))
            l = self._layer_by_id(lid)
            if not l:
                return None, (-32001, "Layer not found")
            self.active_layer_id = lid
            return self._layer_json(l, False), None

        if method == "layer.reorder":
            self._push_undo()
            order = list(params.get("order", []))
            by_id = {l.layer_id: l for l in self.layers}
            if set(order) != set(by_id.keys()):
                return None, (-32602, "Invalid order")
            self.layers = [by_id[lid] for lid in order]
            return {"layers": [self._layer_json(l, False) for l in self.layers]}, None

        if method == "layer.moveShapes":
            self._push_undo()
            tlid = str(params.get("target_layer_id", ""))
            if not self._layer_by_id(tlid):
                return None, (-32001, "Target layer not found")
            out = []
            for sid in params.get("shape_ids", []):
                s = self.shapes.get(sid)
                if s:
                    s.layer_id = tlid
                    out.append(self._shape_json(s))
            return {"shapes": out}, None

        if method == "layer.divideByColor":
            self._push_undo()
            colors = sorted({s.color for s in self.shapes.values()})
            created = []
            if len(colors) > 1:
                for c in colors:
                    lid = "lyr_" + uuid.uuid4().hex[:12]
                    nl = MockLayer(lid, f"Color {c}", color=c)
                    self.layers.append(nl)
                    created.append(self._layer_json(nl, False))
                    for s in self.shapes.values():
                        if s.color == c:
                            s.layer_id = lid
            return {"created_layers": created, "layers": [self._layer_json(l, False) for l in self.layers]}, None

        if method == "cam.checkBounds":
            oob = []
            for s in self.shapes.values():
                if s.x_mm < 0 or s.y_mm < 0 or s.x_mm + s.width_mm > self.width_mm or s.y_mm + s.height_mm > self.height_mm:
                    oob.append({"shape_id": s.shape_id})
            return {
                "within_bounds": len(oob) == 0,
                "work_area_mm": {"width": self.width_mm, "height": self.height_mm},
                "checked_shapes": len(self.shapes),
                "out_of_bounds_items": oob,
            }, None

        if method == "cam.setDocSettings":
            self._push_undo()
            if "dpi" in params:
                self.dpi = float(params["dpi"])
            return {"dpi": self.dpi, "dpmm": self.dpi / 25.0, "path_sort": self.path_sort}, None

        if method == "cam.exportGcode":
            if not self.shapes:
                return None, (-32004, "Canvas has no visible shapes")
            lines = ["$H", "G90", "M4S0"]
            oob = False
            for s in self.shapes.values():
                lyr = self._layer_by_id(s.layer_id)
                spd = int((lyr.speed if lyr else 20.0) * 60)
                pwr = int((lyr.power if lyr else 30.0) * 10)
                x0, y0 = s.x_mm, s.y_mm
                x1, y1 = s.x_mm + s.width_mm, s.y_mm + s.height_mm
                if x0 < 0 or y0 < 0 or x1 > self.width_mm or y1 > self.height_mm:
                    oob = True
                lines.extend([
                    f"G0 X{x0:.3f} Y{y0:.3f}",
                    f"G1 F{spd} X{x1:.3f} Y{y0:.3f} S{pwr}",
                    f"G1 X{x1:.3f} Y{y1:.3f}",
                    f"G1 X{x0:.3f} Y{y1:.3f}",
                    f"G1 X{x0:.3f} Y{y0:.3f} S0",
                ])
            lines.append("M5")
            lines.append("M2")
            gcode = "\n".join(lines)
            out_path = str(params.get("output_path", "")).strip()
            if out_path:
                with open(out_path, "w", encoding="utf-8") as fh:
                    fh.write(gcode)
            res: dict[str, Any] = {
                "line_count": len(lines),
                "estimated_time_sec": 12.5,
                "exceeds_boundary": oob,
                "synced_to_panel": bool(params.get("sync_to_panel", True)),
                "output_path": out_path,
                "gcode_preview_head": "\n".join(lines[:20]),
                "gcode_preview_tail": "\n".join(lines[-20:]),
            }
            if params.get("return_content"):
                res["gcode"] = gcode
            return res, None

        if method == "document.save":
            out_path = str(params.get("output_path", "")).strip()
            if not out_path.lower().endswith(".bb"):
                return None, (-32602, "output_path must end with .bb")
            snapshot = {
                "layers": [self._layer_json(l, True) for l in self.layers],
                "active_layer_id": self.active_layer_id,
                "dpi": self.dpi,
            }
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_text(json.dumps(snapshot), encoding="utf-8")
            return {
                "output_path": out_path,
                "size_bytes": Path(out_path).stat().st_size,
                "layer_count": len(self.layers),
                "total_shapes": len(self.shapes),
            }, None

        if method == "document.open":
            in_path = str(params.get("file_path", "")).strip()
            if not in_path.lower().endswith(".bb") or not Path(in_path).exists():
                return None, (-32602, "file_path must point to an existing .bb file")
            snapshot = json.loads(Path(in_path).read_text(encoding="utf-8"))
            self.layers = []
            self.shapes = {}
            for ldata in snapshot.get("layers", []):
                ml = MockLayer(
                    layer_id=ldata["layer_id"],
                    name=ldata["name"],
                    color=ldata["color"],
                    layer_type=ldata["type"],
                    power=ldata["power"],
                    speed=ldata["speed"],
                    repeat=ldata["repeat"],
                    visible=ldata["visible"],
                    locked=ldata["locked"],
                    fill_interval=ldata["fill_interval"],
                    fill_angle=ldata["fill_angle"],
                )
                self.layers.append(ml)
                for sdata in ldata.get("shapes", []):
                    bb = sdata["bbox_mm"]
                    ms = MockShape(
                        shape_id=sdata["shape_id"],
                        shape_type=sdata["type"],
                        layer_id=ml.layer_id,
                        x_mm=bb["x"],
                        y_mm=bb["y"],
                        width_mm=bb["width"],
                        height_mm=bb["height"],
                        text=sdata.get("text", ""),
                    )
                    self.shapes[ms.shape_id] = ms
            self.active_layer_id = snapshot.get("active_layer_id", self.layers[0].layer_id if self.layers else "")
            self.dpi = float(snapshot.get("dpi", self.dpi))
            return {
                "file_path": in_path,
                "layer_count": len(self.layers),
                "total_shapes": len(self.shapes),
                "width_mm": self.width_mm,
                "height_mm": self.height_mm,
            }, None

        return None, (-32601, f"Method not found or disabled in Phase 1: {method}")


class MockBridgeServer:
    """In-memory HTTP + JSON-RPC 2.0 server mimicking Swiftray McpBridge for tests."""

    def __init__(self, token: str = "test-token", port: int = 0) -> None:
        self.token = token
        self.state = MockSwiftrayState()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _check_host_origin(self) -> bool:
                host = (self.headers.get("Host") or "").lower()
                if not (host.startswith("127.0.0.1") or host.startswith("localhost")):
                    self._send_json(403, {"error": "Invalid Host header"})
                    return False
                if "Origin" in self.headers:
                    self._send_json(403, {"error": "Browser Origin not allowed"})
                    return False
                return True

            def do_GET(self) -> None:
                if not self._check_host_origin():
                    return
                if self.path == "/health":
                    self._send_json(200, {"status": "ok", "bridge_protocol_version": "1.0.0", "canvas_ready": True})
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                if not self._check_host_origin():
                    return
                if self.path != "/rpc":
                    self._send_json(404, {"error": "Not found"})
                    return
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {parent.token}":
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                result, err = parent.state.dispatch(body.get("method", ""), body.get("params") or {})
                resp: dict[str, Any] = {"jsonrpc": "2.0", "id": body.get("id")}
                if err:
                    resp["error"] = {"code": err[0], "message": err[1]}
                else:
                    resp["result"] = result
                self._send_json(200, resp)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> MockBridgeServer:
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw

from swiftray_mcp.bridge_client import BridgeError, SwiftrayBridgeClient
from swiftray_mcp.server import create_mcp_server

_REPO_PARENT = Path(__file__).resolve().parents[2]
SWIFTRAY_BIN = Path(
    os.environ.get("SWIFTRAY_BIN")
    or (_REPO_PARENT / "swiftray" / "build" / "Swiftray")
)
_PREVIEW_DIR_ENV = os.environ.get("SWIFTRAY_E2E_PREVIEW_DIR")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _call_json(mcp, name: str, arguments: dict) -> dict:
    res = await mcp.call_tool(name, arguments)
    assert not res.is_error, f"{name} failed: {res.content}"
    return json.loads(res.content[0].text)


async def _reset_canvas(mcp) -> str:
    """Reset the live Swiftray document to one clean unlocked visible default layer."""
    state = await _call_json(mcp, "get_canvas_state", {})
    for layer in state["layers"]:
        if layer["locked"] or not layer["visible"]:
            await _call_json(
                mcp,
                "manage_layer",
                {"action": "update", "layer_id": layer["layer_id"], "locked": False, "visible": True},
            )
    await _call_json(mcp, "delete_shapes", {"clear_all": True})

    state = await _call_json(mcp, "get_canvas_state", {})
    layers = state["layers"]
    keep_id = layers[0]["layer_id"]
    await _call_json(mcp, "manage_layer", {"action": "set_active", "layer_id": keep_id})
    for extra in layers[1:]:
        await _call_json(mcp, "manage_layer", {"action": "delete", "layer_id": extra["layer_id"]})
    await _call_json(
        mcp,
        "manage_layer",
        {
            "action": "update",
            "layer_id": keep_id,
            "name": "Default",
            "color": "#3F51B5",
            "type": "line",
            "power": 30.0,
            "speed": 20.0,
            "repeat": 1,
            "visible": True,
            "locked": False,
        },
    )
    return keep_id


@pytest.fixture(scope="module")
def swiftray_daemon():
    if not SWIFTRAY_BIN.exists():
        pytest.skip("Linux Swiftray binary not built")

    port = _free_port()
    token = "e2e-real-swiftray-token-2026"
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["SWIFTRAY_MCP_ENABLE"] = "1"
    env["SWIFTRAY_MCP_PORT"] = str(port)
    env["SWIFTRAY_MCP_TOKEN"] = token

    proc = subprocess.Popen(
        [str(SWIFTRAY_BIN)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        ready = False
        with httpx.Client(timeout=2.0) as http:
            for _ in range(50):
                if proc.poll() is not None:
                    stderr_out = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
                    pytest.fail(f"Swiftray exited prematurely ({proc.returncode}): {stderr_out}")
                try:
                    r = http.get(f"{base_url}/health")
                    if r.status_code == 200 and r.json().get("canvas_ready") is True:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)

        assert ready, "Real Swiftray McpBridge /health did not become ready within 10s"
        yield base_url, token
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.asyncio
async def test_e2e_real_swiftray_binary(swiftray_daemon, tmp_path: Path):
    base_url, token = swiftray_daemon

    # 1. Security checks against real C++ QTcpServer
    async with httpx.AsyncClient(timeout=5.0) as http:
        r_no_auth = await http.post(f"{base_url}/rpc", json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"})
        assert r_no_auth.status_code == 401

        r_origin = await http.post(
            f"{base_url}/rpc",
            headers={"Authorization": f"Bearer {token}", "Origin": "https://attacker.invalid"},
            json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"},
        )
        assert r_origin.status_code == 403

        r_host = await http.post(
            f"{base_url}/rpc",
            headers={"Authorization": f"Bearer {token}", "Host": "evil.invalid"},
            json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"},
        )
        assert r_host.status_code == 403

    client = SwiftrayBridgeClient(base_url, token)
    mcp = create_mcp_server(bridge_client=client)

    # Ensure Phase 1 forbidden hardware endpoint fails cleanly
    with pytest.raises(BridgeError) as exc_info:
        await client.call("machine.fireLaser", {"power": 50})
    assert exc_info.value.code == -32601

    # 2. Clear state & inspect machine info
    await _reset_canvas(mcp)
    info = await _call_json(mcp, "get_machine_info", {})
    assert info["machine"]["width_mm"] > 0

    # 3. Draw primitives + text + import SVG
    rect_res = await _call_json(
        mcp,
        "add_primitive",
        {"kind": "rect", "x_mm": 15.0, "y_mm": 15.0, "width_mm": 40.0, "height_mm": 25.0},
    )
    rect_id = rect_res["shape_id"]
    assert abs(rect_res["bbox_mm"]["x"] - 15.0) < 0.2
    assert abs(rect_res["bbox_mm"]["width"] - 40.0) < 0.2

    txt_res = await _call_json(
        mcp,
        "add_text",
        {"text": "FLUX", "x_mm": 20.0, "y_mm": 50.0, "point_size": 80},
    )
    txt_id = txt_res["shape_id"]
    assert txt_res["type"] == "text"

    svg_xml = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" viewBox="0 0 1000 1000">'
        '<circle cx="700" cy="300" r="100" fill="none" stroke="#ff0000"/>'
        "</svg>"
    )
    svg_res = await _call_json(mcp, "import_svg_string", {"svg_content": svg_xml, "layer_mode": "by_colors"})
    assert svg_res["shape_count"] >= 1

    # 4. Transform + Layer update
    tr_res = await _call_json(mcp, "transform_shapes", {"shape_ids": [rect_id], "dx_mm": 5.0, "dy_mm": 5.0})
    assert abs(tr_res["shapes"][0]["bbox_mm"]["x"] - 20.0) < 0.2

    state = await _call_json(mcp, "get_canvas_state", {})
    assert state["total_shapes"] >= 3
    active_lid = state["active_layer_id"]
    lyr_upd = await _call_json(
        mcp,
        "manage_layer",
        {"action": "update", "layer_id": active_lid, "power": 65.0, "speed": 15.0, "repeat": 1},
    )
    assert lyr_upd["power"] == 65.0
    assert lyr_upd["speed"] == 15.0

    # 5. Real offscreen PNG preview from Swiftray C++ QPainter
    prev_res = await mcp.call_tool("get_canvas_preview", {"include_grid": True, "max_size_px": 512})
    assert not prev_res.is_error
    prev_content = prev_res.content
    assert prev_content[0].type == "image"
    assert len(prev_content[0].data) > 500

    preview_dir = Path(_PREVIEW_DIR_ENV) if _PREVIEW_DIR_ENV else tmp_path
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / "canvas_preview.png").write_bytes(base64.b64decode(prev_content[0].data))

    # 6. Bounds check & real ToolpathExporter G-code export (no modal dialogs!)
    bounds = await _call_json(mcp, "check_workspace_bounds", {})
    assert bounds["within_bounds"] is True

    gcode_file = tmp_path / "real_swiftray.gcode"
    exp = await _call_json(
        mcp,
        "export_gcode",
        {"output_path": str(gcode_file), "return_content": True, "sync_to_panel": True},
    )
    assert gcode_file.exists()
    assert exp["synced_to_panel"] is True
    assert exp["line_count"] > 10
    assert exp["estimated_time_sec"] > 0
    assert "G1" in exp["gcode"]

    # 7. Visually preview the REAL Swiftray-generated G-code
    gprev_res = await mcp.call_tool(
        "preview_gcode",
        {"gcode": exp["gcode"], "overlay_canvas_preview": True, "max_size_px": 512},
    )
    assert not gprev_res.is_error
    gprev_content = gprev_res.content
    assert gprev_content[0].type == "image"
    (preview_dir / "gcode_preview.png").write_bytes(base64.b64decode(gprev_content[0].data))
    gstats = json.loads(gprev_content[1].text)
    assert gstats["burn_segments"] > 0
    assert gstats["burn_distance_mm"] > 10.0

    # 8. Verify Undo/Redo on real Document stack
    before_count = state["total_shapes"]
    await _call_json(mcp, "delete_shapes", {"shape_ids": [txt_id]})
    after_del = await _call_json(mcp, "get_canvas_state", {})
    assert after_del["total_shapes"] == before_count - 1

    undo_res = await _call_json(mcp, "undo_redo", {"action": "undo", "steps": 1})
    assert undo_res["total_shapes"] == before_count


@pytest.mark.asyncio
async def test_e2e_multilayer_engrave_score_cut(swiftray_daemon, tmp_path: Path):
    """Multi-layer workflow: Fill Engrave -> Line Score -> Outer Cut (executed last)."""
    base_url, token = swiftray_daemon
    client = SwiftrayBridgeClient(base_url, token)
    mcp = create_mcp_server(bridge_client=client)

    cut_id = await _reset_canvas(mcp)
    await _call_json(
        mcp,
        "manage_layer",
        {
            "action": "update",
            "layer_id": cut_id,
            "name": "Outer Cut",
            "color": "#FF0000",
            "type": "line",
            "power": 95.0,
            "speed": 6.0,
            "repeat": 2,
        },
    )
    score_layer = await _call_json(
        mcp,
        "manage_layer",
        {
            "action": "create",
            "name": "Score Border",
            "color": "#00AA00",
            "type": "line",
            "power": 40.0,
            "speed": 45.0,
            "repeat": 1,
        },
    )
    score_id = score_layer["layer_id"]

    engrave_layer = await _call_json(
        mcp,
        "manage_layer",
        {
            "action": "create",
            "name": "Engrave Fill",
            "color": "#0000FF",
            "type": "fill",
            "power": 30.0,
            "speed": 120.0,
            "repeat": 1,
            "fill_interval": 0.25,
            "fill_angle": 0.0,
        },
    )
    engrave_id = engrave_layer["layer_id"]

    # ToolpathExporter iterates doc.layers() in reverse (crbegin -> crend):
    # order=[cut_id, score_id, engrave_id] => Engrave Fill runs 1st, Score 2nd, Outer Cut LAST.
    reorder_res = await _call_json(
        mcp,
        "manage_layer",
        {"action": "reorder", "order": [cut_id, score_id, engrave_id]},
    )
    assert [l["layer_id"] for l in reorder_res["layers"]] == [cut_id, score_id, engrave_id]

    # Add shapes per layer for a 70x50 mm keychain badge
    await _call_json(
        mcp,
        "add_primitive",
        {
            "kind": "rect",
            "x_mm": 10.0,
            "y_mm": 10.0,
            "width_mm": 70.0,
            "height_mm": 50.0,
            "corner_radius_mm": 5.0,
            "layer_id": cut_id,
        },
    )
    await _call_json(
        mcp,
        "add_primitive",
        {"kind": "circle", "x_mm": 14.0, "y_mm": 32.0, "radius_mm": 3.0, "layer_id": cut_id},
    )
    await _call_json(
        mcp,
        "add_primitive",
        {
            "kind": "rect",
            "x_mm": 14.0,
            "y_mm": 14.0,
            "width_mm": 62.0,
            "height_mm": 42.0,
            "corner_radius_mm": 3.0,
            "layer_id": score_id,
        },
    )
    await _call_json(
        mcp,
        "add_text",
        {"text": "FLUX", "x_mm": 26.0, "y_mm": 24.0, "point_size": 90, "layer_id": engrave_id},
    )
    await _call_json(
        mcp,
        "add_primitive",
        {"kind": "polygon", "sides": 6, "x_mm": 62.0, "y_mm": 26.0, "radius_mm": 6.0, "layer_id": engrave_id},
    )

    exp = await _call_json(
        mcp,
        "export_gcode",
        {"return_content": True, "sync_to_panel": False},
    )
    gcode = exp["gcode"]
    # Speed F = mm/s * 60: Engrave F7200 (120), Score F2700 (45), Cut F360 (6)
    idx_engrave = gcode.find("F7200")
    idx_score = gcode.find("F2700")
    idx_cut = gcode.find("F360")
    assert idx_engrave != -1, "Engrave fill feedrate F7200 missing"
    assert idx_score != -1, "Score line feedrate F2700 missing"
    assert idx_cut != -1, "Cut line feedrate F360 missing"
    assert idx_engrave < idx_score < idx_cut, (
        f"Expected Engrave ({idx_engrave}) -> Score ({idx_score}) -> Cut ({idx_cut}) order"
    )
    assert "S300" in gcode
    assert "S400" in gcode
    assert "S950" in gcode
    # repeat=2 on Outer Cut emits multiple F360/cut sections or passes
    assert gcode.count("F360") >= 2

    # Save visual snapshots for verification
    prev_res = await mcp.call_tool("get_canvas_preview", {"include_grid": True, "max_size_px": 640})
    assert not prev_res.is_error
    preview_dir = Path(_PREVIEW_DIR_ENV) if _PREVIEW_DIR_ENV else tmp_path
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / "multilayer_canvas.png").write_bytes(base64.b64decode(prev_res.content[0].data))

    gprev_res = await mcp.call_tool(
        "preview_gcode",
        {"gcode": gcode, "overlay_canvas_preview": True, "max_size_px": 640},
    )
    assert not gprev_res.is_error
    (preview_dir / "multilayer_gcode.png").write_bytes(base64.b64decode(gprev_res.content[0].data))
    gstats = json.loads(gprev_res.content[1].text)
    assert gstats["burn_segments"] > 20
    assert gstats["exceeds_work_area"] is False


@pytest.mark.asyncio
async def test_e2e_full_rpc_coverage_and_guards(swiftray_daemon, tmp_path: Path):
    """Exercise remaining shapes, bitmap invert/sharpen/dither/trace, layer guards, doc settings, and all 4 resources."""
    base_url, token = swiftray_daemon
    client = SwiftrayBridgeClient(base_url, token)
    mcp = create_mcp_server(bridge_client=client)

    default_id = await _reset_canvas(mcp)

    # 1. system.ping & cam.setDocSettings
    ping = await client.call("system.ping")
    assert ping["ok"] is True
    assert ping["canvas_ready"] is True

    doc_res = await client.call("cam.setDocSettings", {"dpi": 254.0, "path_sort": "nested_sort"})
    assert abs(doc_res["dpi"] - 254.0) < 0.01

    # 2. All remaining primitives + align/flip + group/ungroup + undo/redo
    circ = await _call_json(mcp, "add_primitive", {"kind": "circle", "x_mm": 10.0, "y_mm": 10.0, "radius_mm": 8.0})
    ell = await _call_json(
        mcp, "add_primitive", {"kind": "ellipse", "x_mm": 40.0, "y_mm": 10.0, "width_mm": 20.0, "height_mm": 12.0}
    )
    line = await _call_json(
        mcp, "add_primitive", {"kind": "line", "x_mm": 10.0, "y_mm": 40.0, "x2_mm": 50.0, "y2_mm": 55.0}
    )
    poly = await _call_json(
        mcp, "add_primitive", {"kind": "polygon", "sides": 5, "x_mm": 70.0, "y_mm": 10.0, "radius_mm": 10.0}
    )

    await _call_json(mcp, "align_or_flip_shapes", {"shape_ids": [circ["shape_id"], ell["shape_id"]], "action": "left"})
    await _call_json(mcp, "align_or_flip_shapes", {"shape_ids": [poly["shape_id"]], "action": "h_flip"})

    grp = await _call_json(mcp, "group_shapes", {"shape_ids": [circ["shape_id"], line["shape_id"]], "ungroup": False})
    grp_id = grp["shapes"][0]["shape_id"]
    ungrp = await _call_json(mcp, "group_shapes", {"shape_ids": [grp_id], "ungroup": True})
    assert len(ungrp["shapes"]) == 2

    await _call_json(mcp, "undo_redo", {"action": "undo", "steps": 1})
    await _call_json(mcp, "undo_redo", {"action": "redo", "steps": 1})

    # 3. High-contrast bitmap import -> invert -> sharpen (OpenCV unsharp mask) -> set_dither -> Potrace trace
    logo_path = tmp_path / "logo.png"
    img = Image.new("L", (64, 64), 255)
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 47, 47], fill=0)
    img.save(logo_path)

    imp = await _call_json(mcp, "import_file", {"file_path": str(logo_path), "layer_mode": "single_layer"})
    bmp_id = imp["imported_shapes"][0]["shape_id"]

    inv = await _call_json(mcp, "process_bitmap", {"shape_id": bmp_id, "operation": "invert"})
    sharp = await _call_json(
        mcp,
        "process_bitmap",
        {"shape_id": inv["shape_id"], "operation": "sharpen", "sharpness": 3, "radius": 2},
    )
    dith = await _call_json(
        mcp,
        "process_bitmap",
        {"shape_id": sharp["shape_id"], "operation": "set_dither", "gradient": False, "threshold": 120, "pwm": False},
    )
    traced = await _call_json(
        mcp,
        "trace_bitmap",
        {"shape_id": dith["shape_id"], "threshold": 128, "delete_original": False},
    )
    assert traced["type"] == "path"
    assert traced["element_count"] > 0

    # 4. Layer move, divide_by_color, set_active, and delete
    layer2 = await _call_json(mcp, "manage_layer", {"action": "create", "name": "Scratch", "color": "#0088FF"})
    l2_id = layer2["layer_id"]
    await _call_json(mcp, "manage_layer", {"action": "set_active", "layer_id": l2_id})
    await _call_json(mcp, "move_shapes_to_layer", {"shape_ids": [traced["shape_id"]], "target_layer_id": l2_id})
    div_res = await _call_json(mcp, "divide_shapes_by_color", {})
    assert len(div_res["layers"]) >= 2

    # 5. Out-of-bounds check
    oob_rect = await _call_json(
        mcp,
        "add_primitive",
        {"kind": "rect", "x_mm": 450.0, "y_mm": 20.0, "width_mm": 20.0, "height_mm": 20.0},
    )
    bounds_oob = await _call_json(mcp, "check_workspace_bounds", {})
    assert bounds_oob["within_bounds"] is False
    assert len(bounds_oob["out_of_bounds_items"]) >= 1

    # 6. Locked layer & invisible layer & last-layer guard errors
    await _call_json(mcp, "manage_layer", {"action": "update", "layer_id": l2_id, "locked": True})
    with pytest.raises(BridgeError) as exc_move:
        await client.call("layer.moveShapes", {"shape_ids": [oob_rect["shape_id"]], "target_layer_id": l2_id})
    assert exc_move.value.code == -32002

    with pytest.raises(BridgeError) as exc_del:
        await client.call("canvas.deleteShapes", {"shape_ids": [traced["shape_id"]]})
    assert exc_del.value.code == -32002

    # Unlock, clear, make a shape on an invisible layer -> exportGcode must reject -32004
    await _reset_canvas(mcp)
    await _call_json(mcp, "add_primitive", {"kind": "rect", "x_mm": 10.0, "y_mm": 10.0, "width_mm": 20.0, "height_mm": 20.0})
    await _call_json(mcp, "manage_layer", {"action": "update", "layer_id": default_id, "visible": False})
    with pytest.raises(BridgeError) as exc_empty_export:
        await client.call("cam.exportGcode", {"return_content": True, "sync_to_panel": False})
    assert exc_empty_export.value.code == -32004

    with pytest.raises(BridgeError) as exc_last_layer:
        await client.call("layer.delete", {"layer_id": default_id})
    assert exc_last_layer.value.code == -32002

    # Restore visibility + shape so preview resource is non-trivial
    await _call_json(mcp, "manage_layer", {"action": "update", "layer_id": default_id, "visible": True})

    # 7. All 4 MCP Resources against live Swiftray
    res_info = await mcp.read_resource("swiftray://machine/info")
    assert json.loads(res_info[0].content)["width_mm"] > 0

    res_presets = await mcp.read_resource("swiftray://machine/presets")
    assert "presets" in json.loads(res_presets[0].content)

    res_state = await mcp.read_resource("swiftray://canvas/state")
    assert json.loads(res_state[0].content)["total_shapes"] >= 1

    res_png = await mcp.read_resource("swiftray://canvas/preview.png")
    assert len(res_png[0].content) > 500

    # 8. Real .bb project save + round-trip open
    bb_file = tmp_path / "e2e_roundtrip.bb"
    before_bb = await _call_json(mcp, "get_canvas_state", {})
    saved_bb = await _call_json(mcp, "save_project", {"output_path": str(bb_file)})
    assert bb_file.exists()
    assert saved_bb["size_bytes"] > 100
    assert saved_bb["total_shapes"] == before_bb["total_shapes"]

    await _call_json(mcp, "delete_shapes", {"clear_all": True})
    opened_bb = await _call_json(mcp, "open_project", {"file_path": str(bb_file)})
    assert opened_bb["total_shapes"] == before_bb["total_shapes"]
    assert opened_bb["layer_count"] == len(before_bb["layers"])

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from swiftray_mcp.bridge_client import BridgeError, SwiftrayBridgeClient
from swiftray_mcp.mock_bridge import MockBridgeServer
from swiftray_mcp.server import create_mcp_server


@pytest.mark.asyncio
async def test_mock_bridge_security_checks():
    with MockBridgeServer(token="secret-123") as srv:
        async with httpx.AsyncClient() as http:
            # 1. Missing token -> 401
            r = await http.post(f"{srv.base_url}/rpc", json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"})
            assert r.status_code == 401

            # 2. Wrong token -> 401
            r = await http.post(
                f"{srv.base_url}/rpc",
                headers={"Authorization": "Bearer wrong"},
                json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"},
            )
            assert r.status_code == 401

            # 3. Browser Origin header -> 403
            r = await http.post(
                f"{srv.base_url}/rpc",
                headers={"Authorization": "Bearer secret-123", "Origin": "https://evil.example"},
                json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"},
            )
            assert r.status_code == 403

            # 4. DNS rebinding Host header -> 403
            r = await http.post(
                f"{srv.base_url}/rpc",
                headers={"Authorization": "Bearer secret-123", "Host": "evil.com"},
                json={"jsonrpc": "2.0", "id": 1, "method": "system.ping"},
            )
            assert r.status_code == 403

        # 5. Disabled Phase 1 hardware endpoint -> JSON-RPC -32601
        client = SwiftrayBridgeClient(srv.base_url, "secret-123")
        with pytest.raises(BridgeError) as exc_info:
            await client.call("machine.fireLaser", {"power": 100})
        assert exc_info.value.code == -32601


async def _call_json(mcp, name: str, arguments: dict) -> dict:
    res = await mcp.call_tool(name, arguments)
    assert not res.is_error, f"{name} failed: {res.content}"
    return json.loads(res.content[0].text)


@pytest.mark.asyncio
async def test_all_20_mcp_tools_and_resources_against_mock(tmp_path: Path):
    with MockBridgeServer(token="secret-123") as srv:
        client = SwiftrayBridgeClient(srv.base_url, "secret-123")
        mcp = create_mcp_server(bridge_client=client)

        tools = await mcp.list_tools()
        assert len(tools) == 22
        resources = await mcp.list_resources()
        assert len(resources) == 4

        # 1. Machine info
        info = await _call_json(mcp, "get_machine_info", {})
        assert info["machine"]["name"] == "Lazervida"
        assert info["machine"]["width_mm"] == 406

        # 2. Add primitives & text
        rect_res = await _call_json(mcp, "add_primitive", {"kind": "rect", "x_mm": 20, "y_mm": 20, "width_mm": 50, "height_mm": 30})
        rect_id = rect_res["shape_id"]
        txt_res = await _call_json(mcp, "add_text", {"text": "Lazervida", "x_mm": 25, "y_mm": 60})
        txt_id = txt_res["shape_id"]

        # 3. Import SVG string & file
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm"><rect x="10" y="10" width="20" height="20" stroke="#ff0000"/></svg>'
        svg_res = await _call_json(mcp, "import_svg_string", {"svg_content": svg, "layer_mode": "by_colors"})
        assert svg_res["shape_count"] == 1
        svg_shape_id = svg_res["imported_shapes"][0]["shape_id"]

        bmp_file = tmp_path / "sample.png"
        Image.new("L", (16, 16), 120).save(bmp_file)
        file_res = await _call_json(mcp, "import_file", {"file_path": str(bmp_file)})
        bmp_id = file_res["imported_shapes"][0]["shape_id"]

        # 4. Bitmap process & trace
        proc_res = await _call_json(mcp, "process_bitmap", {"shape_id": bmp_id, "operation": "set_dither", "gradient": False, "threshold": 100})
        assert proc_res["gradient"] is False
        trace_res = await _call_json(mcp, "trace_bitmap", {"shape_id": bmp_id, "delete_original": True})
        traced_id = trace_res["shape_id"]

        # 5. Transform, align, group/ungroup
        tr_res = await _call_json(mcp, "transform_shapes", {"shape_ids": [rect_id], "dx_mm": 10, "dy_mm": 5})
        assert tr_res["shapes"][0]["bbox_mm"]["x"] == 30
        await _call_json(mcp, "align_or_flip_shapes", {"shape_ids": [rect_id, txt_id], "action": "left"})
        grp_res = await _call_json(mcp, "group_shapes", {"shape_ids": [rect_id, txt_id], "ungroup": False})
        grp_id = grp_res["shapes"][0]["shape_id"]
        await _call_json(mcp, "group_shapes", {"shape_ids": [grp_id], "ungroup": True})

        # 6. Layer management, move, divide, bounds
        lyr2 = await _call_json(mcp, "manage_layer", {"action": "create", "name": "Cut Layer", "color": "#FF0000", "power": 90, "speed": 8, "repeat": 2})
        lyr2_id = lyr2["layer_id"]
        await _call_json(mcp, "manage_layer", {"action": "update", "layer_id": lyr2_id, "power": 85})
        await _call_json(mcp, "move_shapes_to_layer", {"shape_ids": [svg_shape_id, traced_id], "target_layer_id": lyr2_id})
        await _call_json(mcp, "divide_shapes_by_color", {})
        bounds = await _call_json(mcp, "check_workspace_bounds", {})
        assert bounds["within_bounds"] is True

        # 7. Visual preview + export + preview_gcode
        prev_res = await mcp.call_tool("get_canvas_preview", {"include_grid": True, "max_size_px": 512})
        assert not prev_res.is_error
        prev_content = prev_res.content
        assert prev_content[0].type == "image"

        gcode_path = tmp_path / "out.gcode"
        exp = await _call_json(mcp, "export_gcode", {"output_path": str(gcode_path), "return_content": True})
        assert gcode_path.exists()
        assert exp["line_count"] > 5

        gprev_res = await mcp.call_tool("preview_gcode", {"gcode": exp["gcode"], "overlay_canvas_preview": True})
        assert not gprev_res.is_error
        gprev_content = gprev_res.content
        assert gprev_content[0].type == "image"
        gstats = json.loads(gprev_content[1].text)
        assert gstats["burn_segments"] > 0

        # 8. Delete, undo/redo, and save/open .bb project
        state_before = await _call_json(mcp, "get_canvas_state", {})
        await _call_json(mcp, "delete_shapes", {"shape_ids": [rect_id]})
        undo_res = await _call_json(mcp, "undo_redo", {"action": "undo", "steps": 1})
        assert undo_res["total_shapes"] == state_before["total_shapes"]

        bb_path = tmp_path / "mock_scene.bb"
        saved = await _call_json(mcp, "save_project", {"output_path": str(bb_path)})
        assert bb_path.exists()
        assert saved["total_shapes"] == state_before["total_shapes"]
        opened = await _call_json(mcp, "open_project", {"file_path": str(bb_path)})
        assert opened["total_shapes"] == state_before["total_shapes"]

        # 9. Resources
        state_res = await mcp.read_resource("swiftray://canvas/state")
        assert json.loads(state_res[0].content)["width_mm"] == 406.0
        png_res = await mcp.read_resource("swiftray://canvas/preview.png")
        assert len(png_res[0].content) > 100

# Swiftray MCP Server (`swiftray-mcp`)

External Python MCP Server bridging AI Agents (Google Antigravity, Claude Desktop, Cursor) with Swiftray's local loopback `McpBridge` (`127.0.0.1:6622`), plus a built-in GRBL + Lazervida `D0`–`D5` high-speed raster G-code visual previewer.

## Phase 1 Safety Boundary

Phase 1 exposes **only** canvas read/edit, visual preview, layer/CAM configuration, G-code export, and G-code visual rendering. It intentionally exposes **no** serial connection, motor jogging, homing, framing, or laser firing endpoints.

## Quick Start

1. Open **Swiftray** → **Preferences** → **MCP Bridge** tab:
   - Check **Enable Local MCP Bridge (127.0.0.1 only)**
   - Click **Copy Config** (copies `SWIFTRAY_BRIDGE_URL` and `SWIFTRAY_BRIDGE_TOKEN`)
2. Install `swiftray-mcp`:
   ```bash
   cd /home/mobo/.gemini/antigravity/scratch/swiftray-mcp/mcp_server
   pip install -e ".[dev]"
   ```
3. Run via `stdio` (default for Antigravity / Claude Desktop / Cursor):
   ```bash
   SWIFTRAY_BRIDGE_URL=http://127.0.0.1:6622 \
   SWIFTRAY_BRIDGE_TOKEN=<your-token> \
   swiftray-mcp --transport stdio
   ```
   Or via Streamable HTTP:
   ```bash
   SWIFTRAY_BRIDGE_URL=http://127.0.0.1:6622 \
   SWIFTRAY_BRIDGE_TOKEN=<your-token> \
   swiftray-mcp --transport streamable-http --host 127.0.0.1 --port 8765
   ```

   (`SWIFTRAY_MCP_TOKEN` is also accepted as a fallback if `SWIFTRAY_BRIDGE_TOKEN` is not set.)

## Cutting vs Engraving & Multi-Layer Order

Swiftray differentiates **Fill Engrave**, **Line Score**, and **Cut** using each layer's `type`, `power` (`0-100%` -> `S = power * 10`), `speed` (`mm/s` -> `F = speed * 60`), and `repeat`:

| Intent | Layer `type` | Typical `speed` (mm/s) | Typical `power` (%) | Typical `repeat` | Notes |
| --- | --- | --- | --- | --- | --- |
| **Fill Engrave (面雕刻)** | `fill` | `80–200` | `15–45` | `1` | Supports `fill_interval` (mm) and `fill_angle` (deg). Bitmaps always raster-engrave. |
| **Line Score (劃線/淺雕)** | `line` | `30–80` | `20–45` | `1` | Scores vector contours without cutting through. |
| **Cut (切割)** | `line` | `3–10` | `85–100` | `1–3` | Slow, high-power contour pass; keep at `order[0]` to cut last. |
| **Fill + Line (填滿+描邊)** | `fill_line` | varies | varies | `1+` | Fills interior then traces the perimeter. |

`ToolpathExporter` exports `doc.layers()` in **reverse order** (`crbegin() -> crend()`, matching the Swiftray UI Layer Panel top-to-bottom). When using `manage_layer(action="reorder", order=[...])`, put the **Cut** layer at index `0` (executes **LAST**) and **Engrave/Fill** layers toward the end of the list (execute **FIRST**) so parts are engraved before being cut free.

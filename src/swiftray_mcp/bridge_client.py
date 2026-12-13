from __future__ import annotations

import os
import uuid
from typing import Any

import httpx


class BridgeError(RuntimeError):
    """Raised when the Swiftray C++ bridge returns a JSON-RPC or HTTP error."""

    def __init__(self, code: int, message: str, http_status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class SwiftrayBridgeClient:
    """Async JSON-RPC 2.0 client for Swiftray's loopback McpBridge."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 120.0,
    ) -> None:
        raw_url = (
            base_url
            or os.environ.get("SWIFTRAY_BRIDGE_URL")
            or "http://127.0.0.1:6622"
        )
        self.base_url = raw_url.rstrip("/")
        self.token = (
            token
            if token is not None
            else (
                os.environ.get("SWIFTRAY_BRIDGE_TOKEN")
                or os.environ.get("SWIFTRAY_MCP_TOKEN", "")
            )
        )
        self.timeout = timeout

    async def health(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{self.base_url}/health")
            if resp.status_code != 200:
                raise BridgeError(-32000, f"HTTP {resp.status_code}: {resp.text}", resp.status_code)
            return resp.json()

    async def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.token:
            raise BridgeError(
                -32000,
                "SWIFTRAY_BRIDGE_TOKEN is not set. Copy it from Swiftray Preferences -> MCP Bridge.",
            )
        payload = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:12],
            "method": method,
            "params": params or {},
        }
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(f"{self.base_url}/rpc", json=payload, headers=headers)
        if resp.status_code != 200:
            try:
                err_body = resp.json()
                msg = err_body.get("error", resp.text)
            except Exception:
                msg = resp.text
            raise BridgeError(-32000, f"HTTP {resp.status_code}: {msg}", resp.status_code)

        data = resp.json()
        if "error" in data and data["error"] is not None:
            err = data["error"]
            raise BridgeError(int(err.get("code", -32000)), str(err.get("message", "Unknown error")), 200)
        result = data.get("result")
        return result if isinstance(result, dict) else {"value": result}

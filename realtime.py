"""WebSocket broadcast hub for real-time menu, price, and logo updates."""

from __future__ import annotations

import json
from typing import Any
from starlette.websockets import WebSocket


class MenuBroadcastHub:
    """Tracks active mobile/dashboard WebSocket listeners and broadcasts snapshot updates."""

    def __init__(self) -> None:
        self._roles: dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket, role: str = "mobile") -> None:
        await websocket.accept()
        self._roles[websocket] = role

    def disconnect(self, websocket: WebSocket) -> None:
        self._roles.pop(websocket, None)

    @property
    def client_count(self) -> int:
        return sum(1 for role in self._roles.values() if role == "mobile")

    @property
    def total_connections(self) -> int:
        return len(self._roles)

    async def broadcast_snapshot(self, snapshot_dict: dict[str, Any], event: str = "menu_updated") -> int:
        if not self._roles:
            return 0
        mobile_count = self.client_count
        payload = json.dumps({"event": event, "snapshot": snapshot_dict, "clients": mobile_count})
        stale: list[WebSocket] = []
        sent_mobile = 0
        for ws, role in list(self._roles.items()):
            try:
                await ws.send_text(payload)
                if role == "mobile":
                    sent_mobile += 1
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)
        return sent_mobile

    async def broadcast_client_count(self) -> None:
        if not self._roles:
            return
        payload = json.dumps({"event": "clients_updated", "clients": self.client_count})
        stale: list[WebSocket] = []
        for ws in list(self._roles.keys()):
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(ws)


hub = MenuBroadcastHub()

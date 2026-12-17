import asyncio
import json
from collections import defaultdict
from typing import Any, Dict, Set

from fastapi import WebSocket


class PosWebSocketManager:
    """Outlet-scoped WebSocket broadcast hub for real-time POS, Tables, and Kitchen KDS."""

    def __init__(self) -> None:
        # Maps outlet_id -> {websocket: is_guest}
        self._connections: Dict[int, Dict[WebSocket, bool]] = defaultdict(dict)

    async def connect(self, outlet_id: int, websocket: WebSocket, *, is_guest: bool = False) -> None:
        await websocket.accept()
        self._connections[int(outlet_id)][websocket] = is_guest

    def disconnect(self, outlet_id: int, websocket: WebSocket) -> None:
        conns = self._connections.get(int(outlet_id))
        if conns:
            conns.pop(websocket, None)
            if not conns:
                self._connections.pop(int(outlet_id), None)

    async def broadcast(self, outlet_id: int, event_type: str, payload: Dict[str, Any] | None = None) -> None:
        conns = list(self._connections.get(int(outlet_id), {}).items())
        if not conns:
            return
        staff_message = json.dumps({"type": event_type, "outletId": int(outlet_id), "payload": payload or {}})
        # Guest QR sockets only receive a stripped refresh hint (no other tables/rooms payload)
        guest_message = json.dumps({"type": event_type, "outletId": int(outlet_id), "payload": {}})
        dead: list[WebSocket] = []
        for ws, is_guest in conns:
            try:
                await asyncio.wait_for(ws.send_text(guest_message if is_guest else staff_message), timeout=2.0)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(outlet_id, ws)


pos_ws_manager = PosWebSocketManager()


async def broadcast_pos_event(outlet_id: int, event_type: str, payload: Dict[str, Any] | None = None) -> None:
    try:
        await pos_ws_manager.broadcast(outlet_id, event_type, payload)
    except Exception:
        pass

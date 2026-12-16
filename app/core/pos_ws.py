import asyncio
import json
from collections import defaultdict
from typing import Any, Dict, Set

from fastapi import WebSocket


class PosWebSocketManager:
    """Outlet-scoped WebSocket broadcast hub for real-time POS, Tables, and Kitchen KDS."""

    def __init__(self) -> None:
        self._connections: Dict[int, Set[WebSocket]] = defaultdict(set)

    async def connect(self, outlet_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections[int(outlet_id)].add(websocket)

    def disconnect(self, outlet_id: int, websocket: WebSocket) -> None:
        conns = self._connections.get(int(outlet_id))
        if conns:
            conns.discard(websocket)
            if not conns:
                self._connections.pop(int(outlet_id), None)

    async def broadcast(self, outlet_id: int, event_type: str, payload: Dict[str, Any] | None = None) -> None:
        conns = list(self._connections.get(int(outlet_id), ()))
        if not conns:
            return
        message = json.dumps({"type": event_type, "outletId": int(outlet_id), "payload": payload or {}})
        dead: list[WebSocket] = []
        for ws in conns:
            try:
                await asyncio.wait_for(ws.send_text(message), timeout=2.0)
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

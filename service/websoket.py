from collections import defaultdict
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

ws_router = APIRouter(tags=["WebSocket"])


class ConnectionManager:
    def __init__(self):
        self.rooms: dict[str, set[WebSocket]] = defaultdict(set)

    async def connect(self, room: str, websocket: WebSocket):
        await websocket.accept()
        self.rooms[room].add(websocket)

    def disconnect(self, room: str, websocket: WebSocket):
        conns = self.rooms.get(room)
        if not conns:
            return
        conns.discard(websocket)
        if not conns:
            del self.rooms[room]

    async def broadcast(self, room: str, message: dict):
        conns = list(self.rooms.get(room, ()))
        for ws in conns:
            try:
                await ws.send_json(message)
            except Exception:
                self.disconnect(room, ws)


manager = ConnectionManager()


@ws_router.websocket("/ws/orders/{order_id}")
async def order_updates_ws(websocket: WebSocket, order_id: int):
    room = f"order:{order_id}"
    await manager.connect(room, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            await manager.broadcast(room, {"order_id": order_id, **data})
    except WebSocketDisconnect:
        manager.disconnect(room, websocket)


@ws_router.websocket("/ws/riders/{rider_id}")
async def rider_location_ws(websocket: WebSocket, rider_id: int):
    room = f"rider:{rider_id}"
    await manager.connect(room, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            await manager.broadcast(room, {"rider_id": rider_id, **data})
    except WebSocketDisconnect:
        manager.disconnect(room, websocket)

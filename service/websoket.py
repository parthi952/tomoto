from collections import defaultdict
from fastapi import WebSocket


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

    def get_active_rider_ids(self) -> set[int]:
        ids: set[int] = set()
        for room, conns in self.rooms.items():
            if room.startswith("rider:") and conns:
                try:
                    ids.add(int(room.split(":", 1)[1]))
                except ValueError:
                    pass
        return ids


manager = ConnectionManager()

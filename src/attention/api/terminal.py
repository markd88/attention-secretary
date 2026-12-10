"""Window access to the Host-owned terminals: list, stream output, type, resize, close. User capability only."""
from __future__ import annotations

import base64
import json
import time

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field


class TerminalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: str = Field(min_length=1, max_length=65536)


class TerminalSize(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cols: int = Field(ge=10, le=500)
    rows: int = Field(ge=5, le=200)


def mount_terminal_api(app, host, auth):
    terminals = host.terminals

    @app.get("/v1/terminals")
    async def listing(request: Request):
        auth.require_user(request)
        return {"terminals": terminals.listing(), "available": terminals.available()}

    @app.get("/v1/terminals/{key}/stream")
    async def stream(key: str, request: Request, after: int = 0, max_seconds: int = 25):
        auth.require_user(request)
        if after < 0 or not 1 <= max_seconds <= 300 or key not in terminals.terminals:
            raise HTTPException(404 if key not in terminals.terminals else 422, "Unknown terminal or invalid request")

        async def frames():
            cursor, deadline, heartbeat = after, time.monotonic() + max_seconds, time.monotonic()
            while time.monotonic() < deadline:
                chunk = terminals.read(key, cursor)
                if chunk["data"] or chunk["truncated"]:
                    cursor = chunk["offset"]
                    yield "data: " + json.dumps({"offset": cursor, "start": chunk["start"], "open": chunk["open"],
                                                 "truncated": chunk["truncated"], "data": base64.b64encode(chunk["data"]).decode()}) + "\n\n"
                elif not chunk["open"]:
                    yield "data: " + json.dumps({"offset": cursor, "open": False, "data": ""}) + "\n\n"
                    return
                else:
                    if time.monotonic() - heartbeat > 10:
                        heartbeat = time.monotonic()
                        yield ": ping\n\n"
                    if await request.is_disconnected():
                        return
                    await terminals.wait_output(key, cursor, timeout=1.0)   # wakes as soon as the tool writes

        return StreamingResponse(frames(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.post("/v1/terminals/{key}/input")
    async def type_in(key: str, body: TerminalInput, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            terminals.write(actor, key, body.data.encode("utf-8"))
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"ok": True}

    @app.post("/v1/terminals/{key}/resize")
    async def resize(key: str, body: TerminalSize, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            terminals.resize(actor, key, body.cols, body.rows)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"ok": True}

    @app.post("/v1/terminals/{key}/close")
    async def close(key: str, request: Request):
        actor = auth.require_user(request, write=True)
        try:
            terminals.close(actor, key)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"ok": True}

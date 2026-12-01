"""FastAPI dashboard: static mobile UI + WebSocket live state + recorder API."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from can_reader.manager import ReaderManager
from can_reader.state import SharedState
from recorder.controller import RecorderController
from recorder.file_services import RecordingFileServices
from recorder.files import (
    PathEscapeError,
    RecordingLockedError,
    build_segments_tar,
)
log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class RecorderConfigPatch(BaseModel):
    start_mph: float | None = None
    stop_mph: float | None = None
    start_hold_s: float | None = None
    stop_hold_s: float | None = None
    can_loss_grace_s: float | None = None
    camera_device: str | None = None
    width: int | None = None
    height: int | None = None
    fps: int | None = None
    video_bitrate_bps: int | None = None
    output_dir: str | None = None
    can_sample_hz: float | None = None
    max_segment_s: float | None = None
    min_free_gb: float | None = None
    sync_host: str | None = None
    sync_user: str | None = None
    sync_dest: str | None = None
    sync_port: int | None = None


class RecorderModeBody(BaseModel):
    mode: str = Field(..., pattern="^(auto|force_on|force_off)$")


class SegmentsBody(BaseModel):
    segments: list[str] = Field(..., min_length=1)


def create_app(
    state: SharedState,
    recorder: RecorderController | None = None,
    files: RecordingFileServices | None = None,
    reader: ReaderManager | None = None,
) -> FastAPI:
    app = FastAPI(title="Sonata CAN Dashboard", docs_url=None, redoc_url=None)
    app.state.shared = state  # type: ignore[attr-defined]
    app.state.recorder = recorder  # type: ignore[attr-defined]
    app.state.files = files  # type: ignore[attr-defined]
    app.state.reader = reader  # type: ignore[attr-defined]

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/record")
    async def record_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "record.html")

    @app.get("/files")
    async def files_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "files.html")

    def _state_payload() -> dict:
        payload = state.snapshot()
        if reader is not None:
            payload["reader"] = reader.ui_status()
        return payload

    @app.get("/api/state")
    async def api_state() -> dict:
        return _state_payload()

    if reader is not None:

        @app.get("/api/reader")
        async def api_reader() -> dict[str, Any]:
            return reader.ui_status()

        @app.post("/api/reader/simulate")
        async def api_reader_simulate() -> dict[str, Any]:
            try:
                return reader.start_simulate()
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.websocket("/ws")
    async def ws_feed(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                await websocket.send_json(_state_payload())
                await asyncio.sleep(0.1)  # ~10 Hz
        except WebSocketDisconnect:
            log.debug("WebSocket client disconnected")
        except Exception as exc:  # noqa: BLE001
            log.debug("WebSocket closed: %s", exc)

    if recorder is not None:

        @app.get("/api/recorder")
        async def api_recorder() -> dict[str, Any]:
            return recorder.status_dict()

        @app.put("/api/recorder/config")
        async def api_recorder_config(body: RecorderConfigPatch) -> dict[str, Any]:
            patch = body.model_dump(exclude_unset=True)
            try:
                recorder.patch_config(patch)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return recorder.status_dict()

        @app.post("/api/recorder/mode")
        async def api_recorder_mode(body: RecorderModeBody) -> dict[str, Any]:
            try:
                recorder.set_mode(body.mode)
            except (ValueError, KeyError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return recorder.status_dict()

    if files is not None and recorder is not None:

        @app.get("/api/files")
        async def api_files_list(
            synced: Literal["all", "yes", "no"] = Query("all"),
        ) -> dict[str, Any]:
            store = files.store()
            return store.list_segments(synced_filter=synced)

        @app.get("/api/files/{segment_id:path}/thumb")
        async def api_files_thumb(segment_id: str) -> FileResponse:
            store = files.store()
            thumb = store.thumb_path(segment_id)
            if thumb is None:
                raise HTTPException(status_code=404, detail="no thumbnail")
            return FileResponse(thumb, media_type="image/jpeg")

        @app.get("/api/files/{segment_id:path}/{name}")
        async def api_files_one_file(segment_id: str, name: str) -> FileResponse:
            store = files.store()
            try:
                path = store.resolve_file(segment_id, name)
            except PathEscapeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            media = "application/octet-stream"
            if name.endswith(".json"):
                media = "application/json"
            elif name.endswith(".mp4"):
                media = "video/mp4"
            return FileResponse(path, media_type=media, filename=name)

        @app.delete("/api/files")
        async def api_files_delete(body: SegmentsBody) -> dict[str, Any]:
            store = files.store()
            try:
                n = store.delete_segments(body.segments)
            except RecordingLockedError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (PathEscapeError, FileNotFoundError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"deleted": n}

        @app.post("/api/files/download")
        async def api_files_download(
            body: SegmentsBody,
            background_tasks: BackgroundTasks,
        ) -> FileResponse:
            store = files.store()
            try:
                if len(body.segments) == 1:
                    sid = body.segments[0]
                    store.assert_mutable(sid)
                    path = store.resolve_file(sid, "video.mp4")
                    return FileResponse(
                        path,
                        media_type="video/mp4",
                        filename=f"{sid.replace('/', '_')}.mp4",
                    )
                root = store.root
                tar_path = build_segments_tar(root, body.segments, store)
                background_tasks.add_task(tar_path.unlink, missing_ok=True)
                stamp = body.segments[0].split("/")[-1]
                return FileResponse(
                    tar_path,
                    media_type="application/x-tar",
                    filename=f"segments-{stamp}-{len(body.segments)}.tar",
                )
            except RecordingLockedError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (PathEscapeError, FileNotFoundError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        @app.post("/api/files/transfer")
        async def api_files_transfer(body: SegmentsBody) -> dict[str, Any]:
            try:
                files.transfer.start_transfer(body.segments)
            except RecordingLockedError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (PathEscapeError, FileNotFoundError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return files.transfer.status_dict()

        @app.get("/api/files/transfer")
        async def api_files_transfer_status() -> dict[str, Any]:
            return files.transfer.status_dict()

        @app.post("/api/files/transfer/cancel")
        async def api_files_transfer_cancel() -> dict[str, Any]:
            files.transfer.cancel()
            return files.transfer.status_dict()

        @app.post("/api/files/ssh-test")
        async def api_files_ssh_test() -> dict[str, Any]:
            from recorder.transfer import test_ssh

            try:
                msg = test_ssh(recorder.get_config())
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"ok": True, "message": msg}

        @app.post("/api/files/sync-refresh")
        async def api_files_sync_refresh() -> dict[str, Any]:
            try:
                synced = files.transfer.refresh_sync()
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"synced_ids": sorted(synced)}

        @app.put("/api/files/sync-config")
        async def api_files_sync_config(body: RecorderConfigPatch) -> dict[str, Any]:
            patch = body.model_dump(
                include={"sync_host", "sync_user", "sync_dest", "sync_port"},
                exclude_unset=True,
            )
            if not patch:
                raise HTTPException(status_code=400, detail="no sync fields")
            try:
                recorder.patch_config(patch)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return recorder.status_dict()

    return app
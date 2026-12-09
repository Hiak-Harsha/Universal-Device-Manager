"""FastAPI backend for UADA dashboard and Android companion agent."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from uada import __version__
from uada.adapters.factory import AdapterFactory
from uada.core.config import get_settings
from uada.core.enums import ConnectionMethod, DeviceStatus, OperatingMode, Platform
from uada.core.exceptions import (
    ApprovalRequiredError,
    DeviceNotFoundError,
    DeviceRevokedError,
    PolicyViolationError,
    UADAError,
)
from uada.core.models import EnrollmentRequest
from uada.db.repository import (
    AuditRepository,
    DeviceRepository,
    RepairHistoryRepository,
    SnapshotRepository,
)
from uada.db.session import Database
from uada.planner.llm import AIOrchestrator, create_planner
from uada.policy.engine import PolicyEngine
from uada.services.diagnostics import DiagnosticsService
from uada.services.driver_repair import DriverRepairService
from uada.services.enrollment import EnrollmentService
from uada.services.screen_time import ScreenTimeService
from uada.services.software import SoftwareService
from uada.services.watchdog import WatchdogReport, WatchdogService


class AskRequest(BaseModel):
    request: str
    approved: bool = False


class ModeRequest(BaseModel):
    mode: OperatingMode


class SoftwareInstallRequest(BaseModel):
    package: str
    approved: bool = False


class FocusRequest(BaseModel):
    package: str = "com.instagram.android"
    limit_minutes: int = 30


class RepairDiagnoseRequest(BaseModel):
    problem: str
    category: str = "touchpad"


class CompanionHeartbeat(BaseModel):
    device_id: str
    app_version: str
    battery_percent: int | None = None


def create_app(db_url: str | None = None) -> FastAPI:
    settings = get_settings()
    database = Database(db_url or settings.database_url)
    factory = AdapterFactory()
    policy = PolicyEngine(mode=settings.operating_mode)
    ws_clients: set[WebSocket] = set()

    async def broadcast_event(event_type: str, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        msg = json.dumps({"type": event_type, "payload": payload}, default=str)
        for ws in list(ws_clients):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            ws_clients.discard(ws)

    async def on_watchdog_report(report: WatchdogReport) -> None:
        await broadcast_event("watchdog_report", report.model_dump(mode="json"))

    watchdog = WatchdogService(database, factory, on_report=on_watchdog_report)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await database.init_models()
        try:
            yield
        finally:
            await watchdog.stop()
            await database.close()

    app = FastAPI(title="UADA Control Plane API", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
            "http://100.122.197.85:8000",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    async def get_db():
        async with database.session() as sess:
            yield sess

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "operating_mode": policy.mode.value,
            "emergency_shutdown": policy.emergency_shutdown,
        }

    @app.post("/api/security/mode")
    async def set_security_mode(body: ModeRequest) -> dict[str, Any]:
        policy.mode = body.mode
        cfg = get_settings()
        cfg.policy_config_path.write_text(
            json.dumps({"operating_mode": body.mode.value}, indent=2),
            encoding="utf-8",
        )
        return {"operating_mode": policy.mode.value}

    @app.get("/api/devices")
    async def list_devices(sess=Depends(get_db)) -> list[dict[str, Any]]:
        devs = await DeviceRepository(sess).list_all()
        return [d.model_dump(mode="json") for d in devs]

    @app.get("/api/devices/guides/{platform}")
    async def get_setup_guide(platform: Platform) -> dict[str, Any]:
        return {"platform": platform.value, "steps": EnrollmentService.get_setup_instructions(platform)}

    @app.post("/api/devices/enroll")
    async def enroll_device(
        req: EnrollmentRequest,
        approve: bool = False,
        test_connection: bool = True,
        sess=Depends(get_db),
    ) -> dict[str, Any]:
        svc = EnrollmentService(DeviceRepository(sess), factory)
        try:
            dev = await svc.enroll(req, approve=approve, test_connection=test_connection)
            return dev.model_dump(mode="json")
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/devices/{device_id}/connect")
    async def connect_device(device_id: str, sess=Depends(get_db)) -> dict[str, Any]:
        svc = EnrollmentService(DeviceRepository(sess), factory)
        try:
            dev = await svc.connect_device(device_id)
            return dev.model_dump(mode="json")
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/devices/{device_id}/disconnect")
    async def disconnect_device(device_id: str, sess=Depends(get_db)) -> dict[str, Any]:
        svc = EnrollmentService(DeviceRepository(sess), factory)
        try:
            dev = await svc.disconnect_device(device_id)
            return dev.model_dump(mode="json")
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/devices/{device_id}/revoke")
    async def revoke_device(device_id: str, sess=Depends(get_db)) -> dict[str, Any]:
        svc = EnrollmentService(DeviceRepository(sess), factory)
        try:
            dev = await svc.revoke_device(device_id)
            return dev.model_dump(mode="json")
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/devices/{device_id}/diagnostics")
    async def run_diagnostics(device_id: str, category: str = "general", sess=Depends(get_db)) -> list[dict[str, Any]]:
        svc = DiagnosticsService(DeviceRepository(sess), factory)
        try:
            findings = await svc.run_diagnostics(device_id, category=category)
            return [f.model_dump(mode="json") for f in findings]
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except DeviceRevokedError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/devices/{device_id}/inventory")
    async def get_inventory(device_id: str, sess=Depends(get_db)) -> dict[str, Any]:
        svc = DiagnosticsService(DeviceRepository(sess), factory)
        try:
            hw, drivers = await svc.get_hardware_and_drivers(device_id)
            return {
                "hardware": [h.model_dump(mode="json") for h in hw],
                "drivers": [d.model_dump(mode="json") for d in drivers],
            }
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/devices/{device_id}/software")
    async def list_software(device_id: str, sess=Depends(get_db)) -> list[dict[str, Any]]:
        svc = SoftwareService(DeviceRepository(sess), AuditRepository(sess), factory)
        try:
            pkgs = await svc.list_installed(device_id)
            return [p.model_dump(mode="json") for p in pkgs]
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/devices/{device_id}/software/install")
    async def install_software(device_id: str, body: SoftwareInstallRequest, sess=Depends(get_db)) -> dict[str, Any]:
        svc = SoftwareService(DeviceRepository(sess), AuditRepository(sess), factory)
        try:
            plan = await svc.plan_install(device_id, body.package)
            auto_ok = body.approved or policy.mode == OperatingMode.AUTONOMOUS
            res = await svc.apply_install(plan, approved=auto_ok, user_request=f"UI install {body.package}")
            return res.model_dump(mode="json")
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/devices/{device_id}/focus/enforce")
    async def enforce_focus(device_id: str, body: FocusRequest, sess=Depends(get_db)) -> dict[str, Any]:
        svc = ScreenTimeService(DeviceRepository(sess), AuditRepository(sess), factory)
        try:
            st = await svc.enforce_limit(device_id, package_id=body.package, limit_minutes=body.limit_minutes)
            return st.model_dump(mode="json")
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/devices/{device_id}/focus/unlock")
    async def unlock_focus(device_id: str, body: FocusRequest, sess=Depends(get_db)) -> dict[str, Any]:
        svc = ScreenTimeService(DeviceRepository(sess), AuditRepository(sess), factory)
        try:
            st = await svc.unlock_package(device_id, package_id=body.package)
            return {"package": body.package, "status": st.value}
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/devices/{device_id}/repair/diagnose")
    async def diagnose_repair(device_id: str, body: RepairDiagnoseRequest, sess=Depends(get_db)) -> dict[str, Any]:
        svc = DriverRepairService(
            DeviceRepository(sess),
            AuditRepository(sess),
            SnapshotRepository(sess),
            RepairHistoryRepository(sess),
            factory,
        )
        try:
            rep = await svc.diagnose(device_id, body.problem, category=body.category)
            return rep.model_dump(mode="json")
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/audit")
    async def list_audit(limit: int = 50, sess=Depends(get_db)) -> list[dict[str, Any]]:
        logs = await AuditRepository(sess).list_recent(limit=limit)
        return [r.model_dump(mode="json") for r in logs]

    @app.get("/api/watchdog/status")
    async def watchdog_status() -> dict[str, Any]:
        return {
            "running": watchdog.running,
            "last_report": watchdog.last_report.model_dump(mode="json") if watchdog.last_report else None,
        }

    @app.post("/api/watchdog/run")
    async def watchdog_run_once() -> dict[str, Any]:
        report = await watchdog.run_once()
        return report.model_dump(mode="json")

    @app.post("/api/watchdog/toggle")
    async def watchdog_toggle(enable: bool = True, interval_seconds: int = 300) -> dict[str, Any]:
        if enable:
            watchdog.start(interval_seconds=max(30, interval_seconds))
        else:
            await watchdog.stop()
        return {"running": watchdog.running}

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket) -> None:
        await websocket.accept()
        ws_clients.add(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            ws_clients.discard(websocket)

    @app.post("/api/ask")
    async def ask_planner(body: AskRequest, sess=Depends(get_db)) -> dict[str, Any]:
        orch = AIOrchestrator(
            DeviceRepository(sess),
            AuditRepository(sess),
            factory,
            policy,
            planner=create_planner(get_settings()),
        )
        plan = await orch.plan_request(body.request)
        results = []
        for action in plan.actions:
            try:
                res = await orch.execute_action(action, approved=body.approved, user_request=body.request)
                results.append(res.model_dump(mode="json"))
            except ApprovalRequiredError as exc:
                raise HTTPException(status_code=409, detail={"approval_required": str(exc), "plan": plan.model_dump(mode="json")})
            except PolicyViolationError as exc:
                raise HTTPException(status_code=403, detail=str(exc))
        return {"intent": plan.intent, "explanation": plan.explanation, "results": results}

    @app.post("/api/companion/heartbeat")
    async def companion_heartbeat(hb: CompanionHeartbeat, sess=Depends(get_db)) -> dict[str, Any]:
        repo = DeviceRepository(sess)
        try:
            dev = await repo.get(hb.device_id)
        except DeviceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if dev.revoked:
            raise HTTPException(status_code=403, detail="Device revoked")
        if dev.connection_method == ConnectionMethod.COMPANION_HTTPS:
            dev.status = DeviceStatus.ONLINE
            await repo.upsert(dev)
        return {"acknowledged": True, "device_id": dev.id, "status": dev.status.value}

    dist_dir = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if (dist_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(dist_dir / "assets")), name="assets")

    @app.get("/")
    async def serve_dashboard():
        index = dist_dir / "index.html"
        if index.is_file():
            return FileResponse(str(index))
        return {"message": "UADA API running. Build frontend/ to serve dashboard."}

    return app


app = create_app()

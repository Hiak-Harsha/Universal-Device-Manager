"""FastAPI backend for UADA dashboard and future Android companion agent."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from uada import __version__
from uada.adapters.factory import AdapterFactory
from uada.core.config import get_settings
from uada.core.enums import ConnectionMethod, DeviceStatus, Platform
from uada.core.exceptions import (
    ApprovalRequiredError,
    DeviceNotFoundError,
    DeviceRevokedError,
    PolicyViolationError,
    UADAError,
)
from uada.core.models import EnrollmentRequest
from uada.db.repository import AuditRepository, DeviceRepository
from uada.db.session import Database
from uada.planner.llm import AIOrchestrator
from uada.policy.engine import PolicyEngine
from uada.services.diagnostics import DiagnosticsService
from uada.services.enrollment import EnrollmentService


class AskRequest(BaseModel):
    request: str
    approved: bool = False


class CompanionHeartbeat(BaseModel):
    device_id: str
    app_version: str
    battery_percent: int | None = None


def create_app(db_url: str | None = None) -> FastAPI:
    settings = get_settings()
    database = Database(db_url or settings.database_url)
    factory = AdapterFactory()
    policy = PolicyEngine(mode=settings.operating_mode)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await database.init_models()
        try:
            yield
        finally:
            await database.close()

    app = FastAPI(title="UADA Control Plane API", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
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

    @app.get("/api/devices")
    async def list_devices(sess=Depends(get_db)) -> list[dict[str, Any]]:
        devs = await DeviceRepository(sess).list_all()
        return [d.model_dump(mode="json") for d in devs]

    @app.post("/api/devices/enroll")
    async def enroll_device(req: EnrollmentRequest, approve: bool = False, sess=Depends(get_db)) -> dict[str, Any]:
        svc = EnrollmentService(DeviceRepository(sess), factory)
        try:
            dev = await svc.enroll(req, approve=approve, test_connection=(req.platform == Platform.MOCK))
            return dev.model_dump(mode="json")
        except UADAError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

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

    @app.get("/api/audit")
    async def list_audit(limit: int = 50, sess=Depends(get_db)) -> list[dict[str, Any]]:
        logs = await AuditRepository(sess).list_recent(limit=limit)
        return [r.model_dump(mode="json") for r in logs]

    @app.post("/api/ask")
    async def ask_planner(body: AskRequest, sess=Depends(get_db)) -> dict[str, Any]:
        orch = AIOrchestrator(DeviceRepository(sess), AuditRepository(sess), factory, policy)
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

    return app


app = create_app()

"""Phase 12 API integration tests."""

from __future__ import annotations

import httpx
import pytest

from uada.api.app import create_app


async def test_api_devices_diagnostics_ask_and_audit(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("UADA_DATA_DIR", str(tmp_path))
    app = create_app(db_url=f"sqlite+aiosqlite:///{tmp_path / 'api.db'}")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            h = await client.get("/api/health")
            assert h.status_code == 200
            assert h.json()["status"] == "ok"

            enroll = await client.post(
                "/api/devices/enroll?approve=true",
                json={
                    "id": "api_m1",
                    "name": "API Mock",
                    "platform": "mock",
                    "connection_method": "mock",
                },
            )
            assert enroll.status_code == 200
            assert enroll.json()["approved"] is True

            devs = await client.get("/api/devices")
            assert len(devs.json()) == 1

            diag = await client.get("/api/devices/api_m1/diagnostics")
            assert diag.status_code == 200
            assert len(diag.json()) >= 1

            ask_unapproved = await client.post(
                "/api/ask",
                json={"request": "Install git on api_m1", "approved": False},
            )
            assert ask_unapproved.status_code == 409

            ask_approved = await client.post(
                "/api/ask",
                json={"request": "Install git on api_m1", "approved": True},
            )
            assert ask_approved.status_code == 200

            audit = await client.get("/api/audit")
            assert audit.status_code == 200
            assert len(audit.json()) >= 1

"""Async repositories for devices, audit logs, snapshots, and repair history."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from uada.core.enums import ActionStatus, ApprovalStatus, ConnectionMethod, DeviceStatus, Platform
from uada.core.exceptions import DeviceNotFoundError
from uada.core.models import (
    AuditRecord,
    DeviceCapabilities,
    DeviceRecord,
    SnapshotRecord,
    SystemInfo,
)
from uada.db.models import AuditLogORM, DeviceORM, RepairHistoryORM, SnapshotORM


def _orm_to_device(row: DeviceORM) -> DeviceRecord:
    sys_info = SystemInfo.model_validate_json(row.system_info_json) if row.system_info_json else None
    caps = DeviceCapabilities.model_validate_json(row.capabilities_json) if row.capabilities_json else None
    return DeviceRecord(
        id=row.id,
        name=row.name,
        platform=Platform(row.platform),
        connection_method=ConnectionMethod(row.connection_method),
        host=row.host,
        port=row.port,
        username=row.username,
        serial=row.serial,
        status=DeviceStatus(row.status),
        approved=row.approved,
        revoked=row.revoked,
        tags=json.loads(row.tags_json or "[]"),
        system_info=sys_info,
        capabilities=caps,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_seen_at=row.last_seen_at,
    )


class DeviceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, device: DeviceRecord) -> DeviceRecord:
        existing = await self._session.get(DeviceORM, device.id)
        now = datetime.now(UTC)
        if existing is None:
            row = DeviceORM(
                id=device.id,
                name=device.name,
                platform=device.platform.value,
                connection_method=device.connection_method.value,
                host=device.host,
                port=device.port,
                username=device.username,
                serial=device.serial,
                status=device.status.value,
                approved=device.approved,
                revoked=device.revoked,
                tags_json=json.dumps(device.tags),
                system_info_json=device.system_info.model_dump_json() if device.system_info else None,
                capabilities_json=device.capabilities.model_dump_json() if device.capabilities else None,
                created_at=device.created_at,
                updated_at=now,
                last_seen_at=device.last_seen_at,
            )
            self._session.add(row)
        else:
            existing.name = device.name
            existing.platform = device.platform.value
            existing.connection_method = device.connection_method.value
            existing.host = device.host
            existing.port = device.port
            existing.username = device.username
            existing.serial = device.serial
            existing.status = device.status.value
            existing.approved = device.approved
            existing.revoked = device.revoked
            existing.tags_json = json.dumps(device.tags)
            existing.system_info_json = (
                device.system_info.model_dump_json() if device.system_info else None
            )
            existing.capabilities_json = (
                device.capabilities.model_dump_json() if device.capabilities else None
            )
            existing.updated_at = now
            existing.last_seen_at = device.last_seen_at
        await self._session.flush()
        return await self.get(device.id)

    async def get(self, device_id: str) -> DeviceRecord:
        row = await self._session.get(DeviceORM, device_id)
        if row is None:
            raise DeviceNotFoundError(f"Device '{device_id}' not found in registry.")
        return _orm_to_device(row)

    async def list_all(self, include_revoked: bool = True) -> list[DeviceRecord]:
        stmt = select(DeviceORM).order_by(DeviceORM.id)
        if not include_revoked:
            stmt = stmt.where(DeviceORM.revoked.is_(False))
        res = await self._session.execute(stmt)
        return [_orm_to_device(r) for r in res.scalars().all()]

    async def delete(self, device_id: str) -> None:
        row = await self._session.get(DeviceORM, device_id)
        if row is None:
            raise DeviceNotFoundError(f"Device '{device_id}' not found in registry.")
        await self._session.delete(row)
        await self._session.flush()


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, entry: AuditRecord) -> None:
        row = AuditLogORM(
            task_id=entry.task_id,
            user_request=entry.user_request,
            target_device=entry.target_device,
            planned_action_json=json.dumps(entry.planned_action, default=str),
            actual_action=entry.actual_action,
            approval_status=entry.approval_status.value,
            timestamp=entry.timestamp,
            result=entry.result.value,
            exit_status=entry.exit_status,
            verification_evidence_json=json.dumps(entry.verification_evidence, default=str),
            error_information=entry.error_information,
            backup_reference=entry.backup_reference,
            rollback_available=entry.rollback_available,
        )
        self._session.add(row)
        await self._session.flush()

    async def list_recent(self, limit: int = 50, device_id: str | None = None) -> list[AuditRecord]:
        stmt = select(AuditLogORM).order_by(desc(AuditLogORM.timestamp)).limit(limit)
        if device_id is not None:
            stmt = stmt.where(AuditLogORM.target_device == device_id)
        res = await self._session.execute(stmt)
        records: list[AuditRecord] = []
        for r in res.scalars().all():
            records.append(
                AuditRecord(
                    task_id=r.task_id,
                    user_request=r.user_request,
                    target_device=r.target_device,
                    planned_action=json.loads(r.planned_action_json),
                    actual_action=r.actual_action,
                    approval_status=ApprovalStatus(r.approval_status),
                    timestamp=r.timestamp,
                    result=ActionStatus(r.result),
                    exit_status=r.exit_status,
                    verification_evidence=json.loads(r.verification_evidence_json),
                    error_information=r.error_information,
                    backup_reference=r.backup_reference,
                    rollback_available=r.rollback_available,
                )
            )
        return records


class SnapshotRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, snap: SnapshotRecord) -> None:
        row = SnapshotORM(
            snapshot_id=snap.snapshot_id,
            device_id=snap.device_id,
            task_id=snap.task_id,
            snapshot_type=snap.snapshot_type,
            payload_json=json.dumps(snap.payload, default=str),
            checksum=snap.checksum,
            created_at=snap.created_at,
        )
        self._session.add(row)
        await self._session.flush()

    async def get(self, snapshot_id: str) -> SnapshotRecord | None:
        row = await self._session.get(SnapshotORM, snapshot_id)
        if row is None:
            return None
        return SnapshotRecord(
            snapshot_id=row.snapshot_id,
            device_id=row.device_id,
            task_id=row.task_id,
            snapshot_type=row.snapshot_type,
            payload=json.loads(row.payload_json),
            checksum=row.checksum,
            created_at=row.created_at,
        )


class RepairHistoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save_record(
        self,
        repair_id: str,
        device_id: str,
        problem_description: str,
        hypotheses: list[dict],
        selected_action: str | None,
        status: str,
        verified: bool,
        unresolved_notes: str | None = None,
    ) -> None:
        existing = await self._session.get(RepairHistoryORM, repair_id)
        if existing is None:
            row = RepairHistoryORM(
                repair_id=repair_id,
                device_id=device_id,
                problem_description=problem_description,
                hypotheses_json=json.dumps(hypotheses, default=str),
                selected_action=selected_action,
                status=status,
                verified=verified,
                unresolved_notes=unresolved_notes,
            )
            self._session.add(row)
        else:
            existing.selected_action = selected_action
            existing.status = status
            existing.verified = verified
            existing.unresolved_notes = unresolved_notes
        await self._session.flush()

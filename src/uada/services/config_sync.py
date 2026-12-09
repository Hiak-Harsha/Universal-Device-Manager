"""Desired-state configuration synchronization, diffing, conflict detection, and rollback."""

from __future__ import annotations

import hashlib
import json
import uuid

import yaml
from pydantic import BaseModel, Field

from uada.adapters.factory import AdapterFactory
from uada.core.enums import ActionStatus, ApprovalStatus, OperationType, RiskLevel
from uada.core.exceptions import (
    ApprovalRequiredError,
    ExecutionError,
    PolicyViolationError,
    RollbackError,
)
from uada.core.models import AuditRecord, PlannedAction, SnapshotRecord
from uada.db.repository import AuditRepository, DeviceRepository, SnapshotRepository


class DesiredState(BaseModel):
    packages: list[str] = Field(default_factory=list)
    files: dict[str, str] = Field(default_factory=dict)


class ConfigManifest(BaseModel):
    name: str
    targets: list[str] = Field(default_factory=list)
    desired_state: DesiredState = Field(default_factory=DesiredState)
    overrides: dict[str, DesiredState] = Field(default_factory=dict)

    def state_for(self, device_id: str) -> DesiredState:
        base_pkgs = list(self.desired_state.packages)
        base_files = dict(self.desired_state.files)
        ov = self.overrides.get(device_id)
        if ov:
            for p in ov.packages:
                if p not in base_pkgs:
                    base_pkgs.append(p)
            base_files.update(ov.files)
        return DesiredState(packages=base_pkgs, files=base_files)


class FileDiff(BaseModel):
    path: str
    exists: bool
    current_content: str | None = None
    desired_content: str
    in_sync: bool
    conflict: bool = False


class ConfigDiff(BaseModel):
    manifest_name: str
    device_id: str
    missing_packages: list[str] = Field(default_factory=list)
    file_diffs: list[FileDiff] = Field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.missing_packages) or any(not f.in_sync for f in self.file_diffs)

    @property
    def has_conflicts(self) -> bool:
        return any(f.conflict for f in self.file_diffs)


class ConfigSyncService:
    """Inspects actual state, computes diffs, applies approved configs, and rolls back."""

    def __init__(
        self,
        device_repo: DeviceRepository,
        audit_repo: AuditRepository,
        snapshot_repo: SnapshotRepository,
        factory: AdapterFactory,
    ) -> None:
        self._devices = device_repo
        self._audit = audit_repo
        self._snapshots = snapshot_repo
        self._factory = factory

    @staticmethod
    def load_manifest(yaml_content: str) -> ConfigManifest:
        raw = yaml.safe_load(yaml_content) or {}
        if "configuration" in raw:
            raw = raw["configuration"]
        return ConfigManifest.model_validate(raw)

    async def diff(self, manifest: ConfigManifest, device_id: str) -> ConfigDiff:
        dev = await self._devices.get(device_id)
        desired = manifest.state_for(device_id)
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            installed_ids = {p.package_id.lower() for p in await adapter.list_installed_software()}
            missing = [p for p in desired.packages if p.lower() not in installed_ids]

            file_diffs: list[FileDiff] = []
            for path, desired_text in desired.files.items():
                try:
                    current_text = await adapter.read_file(path)
                    exists = True
                    in_sync = current_text == desired_text
                    conflict = not in_sync
                except ExecutionError:
                    current_text = None
                    exists = False
                    in_sync = False
                    conflict = False
                file_diffs.append(
                    FileDiff(
                        path=path,
                        exists=exists,
                        current_content=current_text,
                        desired_content=desired_text,
                        in_sync=in_sync,
                        conflict=conflict,
                    )
                )
            return ConfigDiff(
                manifest_name=manifest.name,
                device_id=device_id,
                missing_packages=missing,
                file_diffs=file_diffs,
            )
        finally:
            await adapter.disconnect()

    async def apply(
        self,
        manifest: ConfigManifest,
        device_id: str,
        *,
        approved: bool,
        allow_overwrite_conflicts: bool = False,
    ) -> tuple[str, list[ActionResult]]:
        if not approved:
            raise ApprovalRequiredError("Explicit approval required before applying configuration.")

        current_diff = await self.diff(manifest, device_id)
        if current_diff.has_conflicts and not allow_overwrite_conflicts:
            conflict_paths = [f.path for f in current_diff.file_diffs if f.conflict]
            raise PolicyViolationError(
                f"Configuration conflict detected on existing files: {conflict_paths}. "
                "Inspect diff before overwriting."
            )

        dev = await self._devices.get(device_id)
        adapter = self._factory.create(dev)
        await adapter.connect()
        task_id = f"cfg-{uuid.uuid4().hex[:8]}"
        snap_id = f"snap-{uuid.uuid4().hex[:8]}"
        try:
            # Capture pre-change snapshot
            previous_files = {
                fd.path: fd.current_content for fd in current_diff.file_diffs
            }
            snap_payload = {
                "manifest": manifest.name,
                "previous_files": previous_files,
                "installed_packages_added": list(current_diff.missing_packages),
            }
            raw = json.dumps(snap_payload, sort_keys=True)
            await self._snapshots.save(
                SnapshotRecord(
                    snapshot_id=snap_id,
                    device_id=device_id,
                    task_id=task_id,
                    snapshot_type="config_sync",
                    payload=snap_payload,
                    checksum=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                )
            )

            results: list[ActionResult] = []
            for pkg in current_diff.missing_packages:
                action = PlannedAction(
                    action="install_software",
                    target=device_id,
                    operation_type=OperationType.CONFIGURATION,
                    parameters={"package": pkg},
                    risk_level=RiskLevel.MEDIUM,
                )
                res = await adapter.execute_validated_action(action)
                res.backup_ref = snap_id
                results.append(res)

            for fd in current_diff.file_diffs:
                if not fd.in_sync:
                    action = PlannedAction(
                        action="write_file",
                        target=device_id,
                        operation_type=OperationType.CONFIGURATION,
                        parameters={"path": fd.path, "content": fd.desired_content},
                        risk_level=RiskLevel.MEDIUM,
                    )
                    res = await adapter.execute_validated_action(action)
                    res.backup_ref = snap_id
                    results.append(res)

            await self._audit.record(
                AuditRecord(
                    task_id=task_id,
                    user_request=f"Apply config '{manifest.name}'",
                    target_device=device_id,
                    planned_action={"manifest": manifest.name, "packages": current_diff.missing_packages},
                    actual_action="config_apply",
                    approval_status=ApprovalStatus.APPROVED,
                    result=ActionStatus.SUCCEEDED,
                    verification_evidence={"applied_count": len(results)},
                    backup_reference=snap_id,
                    rollback_available=True,
                )
            )
            return snap_id, results
        finally:
            await adapter.disconnect()

    async def rollback(self, snapshot_id: str) -> None:
        snap = await self._snapshots.get(snapshot_id)
        if snap is None:
            raise RollbackError(f"Snapshot '{snapshot_id}' not found.")

        dev = await self._devices.get(snap.device_id)
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            for path, old_content in snap.payload.get("previous_files", {}).items():
                if old_content is not None:
                    ok = await adapter.write_file(path, old_content)
                    if not ok:
                        raise RollbackError(f"Failed to restore file '{path}' during rollback.")
            for pkg in snap.payload.get("installed_packages_added", []):
                res = await adapter.uninstall_software(pkg)
                if res.status != ActionStatus.SUCCEEDED:
                    raise RollbackError(f"Failed to uninstall '{pkg}' during rollback.")
        except RollbackError:
            raise
        except Exception as exc:
            raise RollbackError(f"Rollback failed: {exc}") from exc
        finally:
            await adapter.disconnect()

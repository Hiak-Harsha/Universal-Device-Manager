"""Structured software installation, update, comparison, and allowlisting engine."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from uada.adapters.factory import AdapterFactory
from uada.core.enums import (
    ActionStatus,
    ApprovalStatus,
    OperationType,
    Platform,
    RiskLevel,
)
from uada.core.exceptions import (
    DeviceRevokedError,
    PolicyViolationError,
    VerificationError,
)
from uada.core.models import (
    ActionResult,
    AuditRecord,
    DeviceRecord,
    PlannedAction,
    SoftwarePackage,
)
from uada.db.repository import AuditRepository, DeviceRepository

ALLOWED_SOURCES: set[str] = {"winget", "apt", "dnf", "homebrew", "adb_pm", "mock_repo"}

TRUSTED_CATALOG: dict[str, dict[Platform, tuple[str, str]]] = {
    "python": {
        Platform.WINDOWS: ("Python.Python.3.12", "winget"),
        Platform.LINUX: ("python3", "apt"),
        Platform.MACOS: ("python@3.12", "homebrew"),
        Platform.MOCK: ("python3", "mock_repo"),
    },
    "git": {
        Platform.WINDOWS: ("Git.Git", "winget"),
        Platform.LINUX: ("git", "apt"),
        Platform.MACOS: ("git", "homebrew"),
        Platform.MOCK: ("git", "mock_repo"),
    },
    "vscode": {
        Platform.WINDOWS: ("Microsoft.VisualStudioCode", "winget"),
        Platform.LINUX: ("code", "apt"),
        Platform.MACOS: ("visual-studio-code", "homebrew"),
        Platform.MOCK: ("vscode", "mock_repo"),
    },
    "firefox": {
        Platform.WINDOWS: ("Mozilla.Firefox", "winget"),
        Platform.LINUX: ("firefox", "apt"),
        Platform.MACOS: ("firefox", "homebrew"),
        Platform.MOCK: ("firefox", "mock_repo"),
    },
    "curl": {
        Platform.WINDOWS: ("cURL.cURL", "winget"),
        Platform.LINUX: ("curl", "apt"),
        Platform.MACOS: ("curl", "homebrew"),
        Platform.MOCK: ("curl", "mock_repo"),
    },
}


@dataclass
class SoftwarePlan:
    device: DeviceRecord
    resolved_package: str
    source: str
    already_installed: bool
    action: PlannedAction


class SoftwareService:
    """Manages trusted software resolution, installation, updates, and verification."""

    def __init__(
        self,
        device_repo: DeviceRepository,
        audit_repo: AuditRepository,
        factory: AdapterFactory,
    ) -> None:
        self._devices = device_repo
        self._audit = audit_repo
        self._factory = factory

    @staticmethod
    def resolve_package(name_or_id: str, platform: Platform, source: str | None = None) -> tuple[str, str]:
        if source is not None and source not in ALLOWED_SOURCES:
            raise PolicyViolationError(
                f"Package source '{source}' is not in the trusted allowlist: {sorted(ALLOWED_SOURCES)}"
            )
        if name_or_id.startswith(("http://", "https://", "ftp://")):
            raise PolicyViolationError(
                "Direct arbitrary executable URLs are forbidden; use a verified package repository."
            )
        key = name_or_id.strip().lower()
        if key in TRUSTED_CATALOG and platform in TRUSTED_CATALOG[key]:
            pkg_id, default_src = TRUSTED_CATALOG[key][platform]
            return pkg_id, source or default_src

        default_source_by_platform = {
            Platform.WINDOWS: "winget",
            Platform.LINUX: "apt",
            Platform.MACOS: "homebrew",
            Platform.ANDROID: "adb_pm",
            Platform.MOCK: "mock_repo",
        }
        return name_or_id, source or default_source_by_platform[platform]

    async def list_installed(self, device_id: str) -> list[SoftwarePackage]:
        dev = await self._devices.get(device_id)
        if dev.revoked:
            raise DeviceRevokedError(f"Device '{device_id}' is revoked.")
        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            return await adapter.list_installed_software()
        finally:
            await adapter.disconnect()

    async def plan_install(
        self,
        device_id: str,
        package_name: str,
        source: str | None = None,
    ) -> SoftwarePlan:
        dev = await self._devices.get(device_id)
        if dev.revoked:
            raise DeviceRevokedError(f"Device '{device_id}' is revoked.")
        pkg_id, resolved_source = self.resolve_package(package_name, dev.platform, source=source)

        adapter = self._factory.create(dev)
        await adapter.connect()
        try:
            installed = await adapter.list_installed_software()
            already = any(p.package_id.lower() == pkg_id.lower() for p in installed)
        finally:
            await adapter.disconnect()

        action = PlannedAction(
            action="install_software",
            target=dev.id,
            operation_type=OperationType.INSTALLATION,
            parameters={"package": pkg_id},
            source=resolved_source,
            requires_admin=dev.platform == Platform.LINUX,
            risk_level=RiskLevel.MEDIUM,
            approval_required=True,
            reversible=True,
            rationale=f"Install verified package '{pkg_id}' from '{resolved_source}'.",
        )
        return SoftwarePlan(
            device=dev,
            resolved_package=pkg_id,
            source=resolved_source,
            already_installed=already,
            action=action,
        )

    async def apply_install(
        self,
        plan: SoftwarePlan,
        *,
        approved: bool,
        user_request: str = "software install",
    ) -> ActionResult:
        if not approved:
            task_id = f"task-{uuid.uuid4().hex[:8]}"
            res = ActionResult(
                task_id=task_id,
                action=plan.action.action,
                target=plan.device.id,
                status=ActionStatus.BLOCKED,
                error="Installation denied or awaiting approval.",
            )
            await self._audit.record(
                AuditRecord(
                    task_id=task_id,
                    user_request=user_request,
                    target_device=plan.device.id,
                    planned_action=plan.action.model_dump(mode="json"),
                    actual_action=plan.action.action,
                    approval_status=ApprovalStatus.DENIED,
                    result=ActionStatus.BLOCKED,
                    error_information=res.error,
                )
            )
            return res

        adapter = self._factory.create(plan.device)
        await adapter.connect()
        try:
            res = await adapter.execute_validated_action(plan.action)
            ver = await adapter.verify_operation(plan.action, res)
            res.verification = ver
            if res.status == ActionStatus.SUCCEEDED and not ver.verified:
                res.status = ActionStatus.FAILED
                res.error = ver.notes or "Post-install verification failed."
                await self._audit.record(
                    AuditRecord(
                        task_id=res.task_id,
                        user_request=user_request,
                        target_device=plan.device.id,
                        planned_action=plan.action.model_dump(mode="json"),
                        actual_action=plan.action.action,
                        approval_status=ApprovalStatus.APPROVED,
                        result=ActionStatus.FAILED,
                        exit_status=res.exit_code,
                        verification_evidence=ver.model_dump(mode="json"),
                        error_information=res.error,
                    )
                )
                raise VerificationError(res.error)

            await self._audit.record(
                AuditRecord(
                    task_id=res.task_id,
                    user_request=user_request,
                    target_device=plan.device.id,
                    planned_action=plan.action.model_dump(mode="json"),
                    actual_action=plan.action.action,
                    approval_status=ApprovalStatus.APPROVED,
                    result=res.status,
                    exit_status=res.exit_code,
                    verification_evidence=ver.model_dump(mode="json"),
                    error_information=res.error,
                    rollback_available=res.rollback_available,
                )
            )
            return res
        finally:
            await adapter.disconnect()

    async def find_outdated(self) -> dict[str, list[SoftwarePackage]]:
        outdated: dict[str, list[SoftwarePackage]] = {}
        for dev in await self._devices.list_all(include_revoked=False):
            adapter = self._factory.create(dev)
            try:
                await adapter.connect()
                pkgs = await adapter.list_installed_software()
                old = [p for p in pkgs if p.outdated]
                if old:
                    outdated[dev.id] = old
            except Exception:
                continue
            finally:
                await adapter.disconnect()
        return outdated

    async def compare_software(self, device_a: str, device_b: str) -> dict[str, list[str]]:
        pkgs_a = {p.package_id: p.version for p in await self.list_installed(device_a)}
        pkgs_b = {p.package_id: p.version for p in await self.list_installed(device_b)}
        only_a = sorted(set(pkgs_a) - set(pkgs_b))
        only_b = sorted(set(pkgs_b) - set(pkgs_a))
        different_versions = sorted(
            k for k in (set(pkgs_a) & set(pkgs_b)) if pkgs_a[k] != pkgs_b[k]
        )
        return {
            f"only_on_{device_a}": only_a,
            f"only_on_{device_b}": only_b,
            "version_differences": different_versions,
        }

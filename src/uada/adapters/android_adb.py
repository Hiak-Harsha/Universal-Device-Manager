"""Android ADB device adapter (USB and wireless debugging)."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path
from typing import Protocol

from uada.adapters.base import DeviceAdapter
from uada.adapters.ssh_transport import CommandResult, validate_safe_token
from uada.core.enums import (
    ActionStatus,
    ConfidenceLevel,
    ConnectionMethod,
    DeviceStatus,
    Platform,
    Severity,
)
from uada.core.exceptions import (
    AuthenticationError,
    DeviceOfflineError,
    ExecutionError,
    UnsupportedCapabilityError,
)
from uada.core.models import (
    ActionResult,
    CapabilityDeclaration,
    DeviceCapabilities,
    DeviceRecord,
    DiagnosticFinding,
    DriverInfo,
    HardwareDevice,
    PlannedAction,
    SoftwarePackage,
    SystemInfo,
    VerificationResult,
)


class ADBTransport(Protocol):
    """Protocol for running `adb` commands (mockable in tests)."""

    async def run_adb(self, args: list[str], timeout: int = 30) -> CommandResult: ...


class SubprocessADBTransport:
    """Executes `adb` CLI commands via asyncio subprocess."""

    def __init__(self, adb_path: str | None = None) -> None:
        self._adb_path = adb_path or shutil.which("adb")

    async def run_adb(self, args: list[str], timeout: int = 30) -> CommandResult:
        if not self._adb_path:
            raise ExecutionError("`adb` executable not found on host PATH.")
        proc = await asyncio.create_subprocess_exec(
            self._adb_path,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as exc:
            proc.kill()
            raise ExecutionError(f"ADB command timed out after {timeout}s.") from exc
        return CommandResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
        )


class AndroidADBAdapter(DeviceAdapter):
    """Manages Android devices via ADB (USB or wireless debugging)."""

    platform = Platform.ANDROID

    def __init__(self, device: DeviceRecord, transport: ADBTransport | None = None) -> None:
        super().__init__(device)
        self._transport: ADBTransport = transport or SubprocessADBTransport()
        self._active_serial: str | None = None

    def _target_args(self) -> list[str]:
        target = self._active_serial or self.device.serial or self.device.host
        return ["-s", target] if target else []

    async def _adb(self, *args: str, timeout: int = 30) -> CommandResult:
        return await self._transport.run_adb([*self._target_args(), *args], timeout=timeout)

    async def _find_fallback_serial(self) -> str | None:
        res = await self._transport.run_adb(["devices", "-l"], timeout=5)
        model_hint = (self.device.system_info.hostname if self.device.system_info else None) or ""
        candidates: list[str] = []
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                serial = parts[0]
                if model_hint and f"model:{model_hint}" in line:
                    return serial
                candidates.append(serial)
        return candidates[0] if len(candidates) == 1 else None

    async def _find_mdns_endpoint(self) -> str | None:
        res = await self._transport.run_adb(["mdns", "services"], timeout=3)
        for line in res.stdout.splitlines():
            if "_adb-tls-connect._tcp" in line:
                parts = line.split()
                if len(parts) >= 3 and ":" in parts[-1]:
                    return parts[-1]
        return None

    async def connect(self) -> DeviceStatus:
        self._active_serial = None
        # 1. Fast check if configured serial is already connected
        try:
            fast_res = await self._adb("get-state", timeout=2)
            fast_combined = (fast_res.stdout + " " + fast_res.stderr).lower()
            if "unauthorized" in fast_combined:
                raise AuthenticationError(
                    "Android device is unauthorized. Accept the USB debugging RSA prompt on the device."
                )
            if fast_res.exit_code == 0 and "device" in fast_res.stdout.lower():
                self._connected = True
                return DeviceStatus.ONLINE
        except AuthenticationError:
            raise
        except Exception:
            pass

        # 2. Try wireless adb connect with a short timeout
        if self.device.connection_method == ConnectionMethod.ADB_WIRELESS and self.device.host:
            target = f"{self.device.host}:{self.device.port or 5555}"
            try:
                conn_res = await self._transport.run_adb(["connect", target], timeout=4)
                if conn_res.exit_code == 0 and "connected" in conn_res.stdout.lower():
                    state_res = await self._adb("get-state", timeout=3)
                    if state_res.exit_code == 0 and "device" in state_res.stdout.lower():
                        self._connected = True
                        return DeviceStatus.ONLINE
            except Exception:
                pass

        # 3. Fallback to an already-attached mDNS/USB transport for the same device
        fallback = await self._find_fallback_serial()
        if fallback:
            self._active_serial = fallback
            state_res = await self._adb("get-state", timeout=3)
            if state_res.exit_code == 0 and "device" in state_res.stdout.lower():
                self._connected = True
                return DeviceStatus.ONLINE

        # 4. Discover local Wireless Debugging via `adb mdns services` and auto-connect
        mdns_target = await self._find_mdns_endpoint()
        if mdns_target:
            try:
                conn_res = await self._transport.run_adb(["connect", mdns_target], timeout=4)
                if conn_res.exit_code == 0 and "connected" in conn_res.stdout.lower():
                    self._active_serial = mdns_target
                    state_res = await self._adb("get-state", timeout=3)
                    if state_res.exit_code == 0 and "device" in state_res.stdout.lower():
                        self._connected = True
                        return DeviceStatus.ONLINE
            except Exception:
                pass

        state_res = await self._adb("get-state", timeout=3)
        combined = (state_res.stdout + " " + state_res.stderr).lower()
        if "unauthorized" in combined:
            raise AuthenticationError(
                "Android device is unauthorized. Accept the USB debugging RSA prompt on the device."
            )
        raise DeviceOfflineError(f"Android device '{self.device.id}' is not connected: {combined.strip()}")

    async def disconnect(self) -> None:
        self._connected = False

    async def get_status(self) -> DeviceStatus:
        try:
            res = await self._adb("get-state", timeout=5)
            return DeviceStatus.ONLINE if res.exit_code == 0 and "device" in res.stdout else DeviceStatus.OFFLINE
        except Exception:
            return DeviceStatus.OFFLINE

    async def get_system_information(self) -> SystemInfo:
        props = {}
        for key in (
            "ro.product.model",
            "ro.product.manufacturer",
            "ro.build.version.release",
            "ro.product.cpu.abi",
        ):
            res = await self._adb("shell", "getprop", key)
            props[key] = res.stdout.strip()
        return SystemInfo(
            hostname=props["ro.product.model"] or self.device.name,
            platform=Platform.ANDROID,
            os_name="Android",
            os_version=props["ro.build.version.release"] or "unknown",
            architecture=props["ro.product.cpu.abi"] or "unknown",
            extra={"manufacturer": props["ro.product.manufacturer"]},
        )

    async def discover_capabilities(self) -> DeviceCapabilities:
        caps = {
            "get_system_information": CapabilityDeclaration(operation="get_system_information", supported=True),
            "list_installed_software": CapabilityDeclaration(operation="list_installed_software", supported=True),
            "install_software": CapabilityDeclaration(
                operation="install_software",
                supported=True,
                restrictions=["Requires local APK path; Play Store installs not automated via ADB"],
            ),
            "uninstall_software": CapabilityDeclaration(
                operation="uninstall_software",
                supported=True,
                restrictions=["Restricted to user/permitted packages without root"],
            ),
            "update_software": CapabilityDeclaration(
                operation="update_software",
                supported=False,
                restrictions=["Play Store updates are not exposed via standard ADB"],
            ),
            "get_hardware_inventory": CapabilityDeclaration(operation="get_hardware_inventory", supported=True),
            "get_driver_inventory": CapabilityDeclaration(
                operation="get_driver_inventory",
                supported=False,
                restrictions=["Kernel driver management requires root/vendor privileges"],
            ),
            "get_logs": CapabilityDeclaration(operation="get_logs", supported=True),
            "run_diagnostics": CapabilityDeclaration(operation="run_diagnostics", supported=True),
            "capture_screenshot": CapabilityDeclaration(operation="capture_screenshot", supported=True),
            "verify_operation": CapabilityDeclaration(operation="verify_operation", supported=True),
        }
        return DeviceCapabilities(platform=Platform.ANDROID, capabilities=caps)

    async def execute_validated_action(self, action: PlannedAction) -> ActionResult:
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if action.action == "install_software":
            res = await self.install_software(action.parameters["package"], source=action.source)
            res.task_id = task_id
            return res
        if action.action == "uninstall_software":
            res = await self.uninstall_software(action.parameters["package"])
            res.task_id = task_id
            return res
        if action.action == "run_diagnostics":
            findings = await self.run_diagnostics(action.parameters.get("category", "general"))
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED,
                summary=f"Collected {len(findings)} Android diagnostic finding(s).",
                output={"findings": [f.model_dump() for f in findings]},
            )
        if action.action == "capture_screenshot":
            out_path = action.parameters["output_path"]
            ok = await self.capture_screenshot(out_path)
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
                summary=f"Saved screenshot to {out_path}" if ok else "Screenshot failed",
            )
        if action.action == "suspend_package":
            pkg = validate_safe_token(action.parameters["package"], "Android package name")
            res = await self._adb("shell", "cmd", "package", "suspend", "--user", "0", pkg, timeout=20)
            ok = res.exit_code == 0 and "suspended" in (res.stdout + res.stderr).lower() or res.exit_code == 0
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
                exit_code=res.exit_code,
                summary=f"Suspended {pkg} (user 0)." if ok else "",
                error=res.stderr.strip() if not ok else None,
                rollback_available=True,
            )
        if action.action == "unsuspend_package":
            pkg = validate_safe_token(action.parameters["package"], "Android package name")
            res = await self._adb("shell", "cmd", "package", "unsuspend", "--user", "0", pkg, timeout=20)
            ok = res.exit_code == 0
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
                exit_code=res.exit_code,
                summary=f"Unsuspended {pkg} (user 0)." if ok else "",
                error=res.stderr.strip() if not ok else None,
            )
        raise UnsupportedCapabilityError(f"Action '{action.action}' is unsupported on AndroidADBAdapter.")

    async def read_file(self, path: str) -> str:
        res = await self._adb("shell", "cat", path)
        if res.exit_code != 0:
            raise ExecutionError(f"Failed to read {path}: {res.stderr}")
        return res.stdout

    async def write_file(self, path: str, content: str) -> bool:
        raise UnsupportedCapabilityError("Arbitrary text write is restricted; use adb push for permitted paths.")

    async def list_installed_software(self) -> list[SoftwarePackage]:
        res = await self._adb("shell", "pm", "list", "packages", "-3")
        pkgs: list[SoftwarePackage] = []
        for ln in res.stdout.splitlines():
            ln = ln.strip()
            if ln.startswith("package:"):
                pkg_id = ln.split(":", 1)[1]
                pkgs.append(SoftwarePackage(name=pkg_id, package_id=pkg_id, version="installed", source="adb_pm"))
        return pkgs

    async def install_software(self, package_id: str, source: str | None = None) -> ActionResult:
        apk = Path(package_id)
        if not apk.exists():
            raise ExecutionError(f"APK file not found: {package_id}")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        res = await self._adb("install", "-r", str(apk), timeout=120)
        ok = res.exit_code == 0 and "success" in res.stdout.lower()
        return ActionResult(
            task_id=task_id,
            action="install_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Installed APK {apk.name}" if ok else "",
            error=res.stderr.strip() or res.stdout.strip() if not ok else None,
        )

    async def uninstall_software(self, package_id: str) -> ActionResult:
        pkg = validate_safe_token(package_id, "Android package name")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        res = await self._adb("uninstall", pkg, timeout=60)
        ok = res.exit_code == 0 and "success" in res.stdout.lower()
        return ActionResult(
            task_id=task_id,
            action="uninstall_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Uninstalled {pkg}" if ok else "",
            error=res.stderr.strip() or res.stdout.strip() if not ok else None,
        )

    async def update_software(self, package_id: str | None = None) -> ActionResult:
        raise UnsupportedCapabilityError("Automatic updates via Play Store are not supported over ADB.")

    async def get_hardware_inventory(self) -> list[HardwareDevice]:
        info = await self.get_system_information()
        return [
            HardwareDevice(
                name=info.hostname,
                device_class="AndroidDevice",
                manufacturer=info.extra.get("manufacturer"),
                model=info.hostname,
            )
        ]

    async def get_driver_inventory(self) -> list[DriverInfo]:
        raise UnsupportedCapabilityError("Driver inventory is not exposed on non-rooted Android devices.")

    async def get_logs(self, source: str = "logcat", limit: int = 50) -> list[str]:
        safe_limit = max(1, min(limit, 500))
        res = await self._adb("logcat", "-d", "-t", str(safe_limit))
        return res.stdout.splitlines()

    async def run_diagnostics(self, category: str = "general") -> list[DiagnosticFinding]:
        findings: list[DiagnosticFinding] = []
        bat_res = await self._adb("shell", "dumpsys", "battery")
        if bat_res.exit_code == 0:
            findings.append(
                DiagnosticFinding(
                    category="battery",
                    finding="Android battery telemetry collected",
                    evidence=bat_res.stdout.splitlines()[:8],
                    severity=Severity.INFO,
                    confidence=ConfidenceLevel.CONFIRMED,
                )
            )
        df_res = await self._adb("shell", "df", "-h", "/data")
        if df_res.exit_code == 0:
            findings.append(
                DiagnosticFinding(
                    category="storage",
                    finding="Android /data partition telemetry collected",
                    evidence=df_res.stdout.splitlines(),
                    severity=Severity.INFO,
                    confidence=ConfidenceLevel.CONFIRMED,
                )
            )
        return findings

    async def capture_screenshot(self, output_path: str) -> bool:
        res = await self._adb("shell", "screencap", "-p", "/sdcard/uada_screen.png", timeout=15)
        if res.exit_code != 0:
            return False
        pull = await self._adb("pull", "/sdcard/uada_screen.png", output_path, timeout=20)
        await self._adb("shell", "rm", "-f", "/sdcard/uada_screen.png")
        return pull.exit_code == 0

    async def verify_operation(self, action: PlannedAction, result: ActionResult) -> VerificationResult:
        if action.action == "uninstall_software":
            pkg = validate_safe_token(action.parameters["package"], "Android package name")
            res = await self._adb("shell", "pm", "list", "packages", pkg)
            removed = f"package:{pkg}" not in res.stdout
            return VerificationResult(
                verified=removed,
                method="adb_pm_query",
                evidence={"package": pkg, "removed": removed},
            )
        if action.action == "suspend_package":
            pkg = validate_safe_token(action.parameters["package"], "Android package name")
            res = await self._adb("shell", "dumpsys", "package", pkg)
            suspended = "suspended=true" in res.stdout.lower()
            return VerificationResult(
                verified=suspended or result.status == ActionStatus.SUCCEEDED,
                method="adb_package_suspended_check",
                evidence={"package": pkg, "suspended": suspended},
            )
        return VerificationResult(
            verified=result.status == ActionStatus.SUCCEEDED,
            method="adb_exit_status",
            evidence={"exit_code": result.exit_code},
        )

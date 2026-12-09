"""Windows device adapter (local PowerShell and remote SSH+PowerShell)."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any, Protocol

from uada.adapters.base import DeviceAdapter
from uada.adapters.ssh_transport import (
    AsyncSSHTransport,
    CommandResult,
    SSHTransport,
    validate_safe_token,
)
from uada.core.enums import (
    ActionStatus,
    ConfidenceLevel,
    ConnectionMethod,
    DeviceStatus,
    Platform,
    RiskLevel,
    Severity,
)
from uada.core.exceptions import (
    ExecutionError,
    InsufficientPrivilegesError,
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
from uada.core.secrets import SecretStore


class PowerShellTransport(Protocol):
    """Protocol for executing PowerShell scripts locally or remotely."""

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def run_ps(self, script: str, timeout: int = 30) -> CommandResult: ...


class LocalPowerShellTransport:
    """Executes PowerShell commands on the local Windows host."""

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def run_ps(self, script: str, timeout: int = 30) -> CommandResult:
        proc = await asyncio.create_subprocess_exec(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as exc:
            proc.kill()
            raise ExecutionError(f"PowerShell command timed out after {timeout}s.") from exc
        return CommandResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
        )


class RemoteSSHPowerShellTransport:
    """Executes PowerShell commands on a remote Windows host over OpenSSH."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str | None = None,
        ssh: SSHTransport | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._ssh = ssh or AsyncSSHTransport()

    async def connect(self) -> None:
        await self._ssh.connect(
            host=self._host,
            port=self._port,
            username=self._username,
            password=self._password,
        )

    async def disconnect(self) -> None:
        await self._ssh.disconnect()

    async def run_ps(self, script: str, timeout: int = 30) -> CommandResult:
        escaped = script.replace('"', '\\"')
        return await self._ssh.run(
            f'powershell -NoProfile -NonInteractive -Command "{escaped}"',
            timeout=timeout,
        )


def _parse_json_output(raw: str) -> Any:
    text = raw.strip()
    if not text:
        return []
    return json.loads(text)


class WindowsAdapter(DeviceAdapter):
    """Manages Windows devices via PowerShell, WinGet, PnPUtil, CIM/WMI, DISM, and SFC."""

    platform = Platform.WINDOWS

    def __init__(
        self,
        device: DeviceRecord,
        secret_store: SecretStore | None = None,
        transport: PowerShellTransport | None = None,
    ) -> None:
        super().__init__(device)
        self._secrets = secret_store or SecretStore()
        if transport is not None:
            self._transport = transport
        elif device.connection_method == ConnectionMethod.LOCAL:
            self._transport = LocalPowerShellTransport()
        else:
            if not device.host or not device.username:
                raise ExecutionError(f"Remote Windows device '{device.id}' requires host and username.")
            pw = self._secrets.get_device_credential(device.id, "ssh_password")
            self._transport = RemoteSSHPowerShellTransport(
                host=device.host,
                port=device.port or 22,
                username=device.username,
                password=pw,
            )

    async def connect(self) -> DeviceStatus:
        await self._transport.connect()
        res = await self._transport.run_ps("Write-Output 'ok'", timeout=10)
        if res.exit_code != 0 or "ok" not in res.stdout:
            raise ExecutionError(f"Windows connection probe failed: {res.stderr}")
        self._connected = True
        return DeviceStatus.ONLINE

    async def disconnect(self) -> None:
        await self._transport.disconnect()
        self._connected = False

    async def get_status(self) -> DeviceStatus:
        if not self._connected:
            return DeviceStatus.DISCONNECTED
        try:
            res = await self._transport.run_ps("Write-Output 'ok'", timeout=5)
            return DeviceStatus.ONLINE if res.exit_code == 0 else DeviceStatus.ERROR
        except Exception:
            self._connected = False
            return DeviceStatus.OFFLINE

    async def get_system_information(self) -> SystemInfo:
        script = (
            "$os = Get-CimInstance Win32_OperatingSystem; "
            "$cs = Get-CimInstance Win32_ComputerSystem; "
            "$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1; "
            "[PSCustomObject]@{"
            "hostname=$env:COMPUTERNAME; os_name=$os.Caption; os_version=$os.Version; "
            "architecture=$os.OSArchitecture; cpu_model=$cpu.Name; "
            "cpu_cores=[int]$cs.NumberOfLogicalProcessors; "
            "memory_total_mb=[int]($cs.TotalPhysicalMemory / 1MB)"
            "} | ConvertTo-Json -Compress"
        )
        res = await self._transport.run_ps(script, timeout=15)
        if res.exit_code != 0:
            raise ExecutionError(f"Failed to query Windows system info: {res.stderr}")
        data = _parse_json_output(res.stdout)
        return SystemInfo(
            hostname=data.get("hostname", self.device.name),
            platform=Platform.WINDOWS,
            os_name=data.get("os_name", "Windows"),
            os_version=data.get("os_version", "unknown"),
            architecture=data.get("architecture", "unknown"),
            cpu_model=data.get("cpu_model"),
            cpu_cores=data.get("cpu_cores"),
            memory_total_mb=data.get("memory_total_mb"),
        )

    async def discover_capabilities(self) -> DeviceCapabilities:
        script = (
            "$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator); "
            "[PSCustomObject]@{"
            "winget=[bool](Get-Command winget -ErrorAction SilentlyContinue); "
            "pnputil=[bool](Get-Command pnputil -ErrorAction SilentlyContinue); "
            "dism=[bool](Get-Command dism -ErrorAction SilentlyContinue); "
            "sfc=[bool](Get-Command sfc -ErrorAction SilentlyContinue); "
            "is_admin=$isAdmin"
            "} | ConvertTo-Json -Compress"
        )
        res = await self._transport.run_ps(script, timeout=15)
        info = _parse_json_output(res.stdout) if res.exit_code == 0 else {}
        has_winget = bool(info.get("winget", False))
        has_pnp = bool(info.get("pnputil", False))
        is_admin = bool(info.get("is_admin", False))

        caps = {
            "get_system_information": CapabilityDeclaration(operation="get_system_information", supported=True),
            "read_file": CapabilityDeclaration(operation="read_file", supported=True),
            "write_file": CapabilityDeclaration(operation="write_file", supported=True),
            "list_installed_software": CapabilityDeclaration(
                operation="list_installed_software", supported=has_winget, dependencies=["winget"]
            ),
            "install_software": CapabilityDeclaration(
                operation="install_software", supported=has_winget, dependencies=["winget"]
            ),
            "uninstall_software": CapabilityDeclaration(
                operation="uninstall_software", supported=has_winget, dependencies=["winget"]
            ),
            "update_software": CapabilityDeclaration(
                operation="update_software", supported=has_winget, dependencies=["winget"]
            ),
            "get_hardware_inventory": CapabilityDeclaration(operation="get_hardware_inventory", supported=True),
            "get_driver_inventory": CapabilityDeclaration(operation="get_driver_inventory", supported=True),
            "get_logs": CapabilityDeclaration(operation="get_logs", supported=True),
            "run_diagnostics": CapabilityDeclaration(operation="run_diagnostics", supported=True),
            "repair_driver": CapabilityDeclaration(
                operation="repair_driver",
                supported=has_pnp,
                requires_admin=True,
                restrictions=[] if is_admin else ["Requires elevated Administrator session"],
            ),
            "system_file_repair": CapabilityDeclaration(
                operation="system_file_repair",
                supported=bool(info.get("dism")) and bool(info.get("sfc")),
                requires_admin=True,
                restrictions=[] if is_admin else ["Requires elevated Administrator session"],
            ),
            "verify_operation": CapabilityDeclaration(operation="verify_operation", supported=True),
        }
        missing = [k for k in ("winget", "pnputil", "dism", "sfc") if not info.get(k, False)]
        return DeviceCapabilities(platform=Platform.WINDOWS, capabilities=caps, missing_dependencies=missing)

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
        if action.action == "update_software":
            res = await self.update_software(action.parameters.get("package"))
            res.task_id = task_id
            return res
        if action.action == "run_diagnostics":
            findings = await self.run_diagnostics(action.parameters.get("category", "general"))
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED,
                summary=f"Collected {len(findings)} diagnostic finding(s).",
                output={"findings": [f.model_dump() for f in findings]},
            )
        if action.action == "repair_driver":
            res = await self._transport.run_ps("pnputil /scan-devices", timeout=30)
            if res.exit_code != 0:
                if "access is denied" in res.stderr.lower() or "administrator" in res.stdout.lower():
                    raise InsufficientPrivilegesError("Administrator privileges required for pnputil.")
                raise ExecutionError(f"pnputil scan failed: {res.stderr or res.stdout}")
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED,
                summary="Triggered PnP device rescan via pnputil.",
                output={"stdout": res.stdout.strip()},
            )
        if action.action == "system_file_repair":
            res = await self._transport.run_ps("sfc /verifyonly", timeout=180)
            if res.exit_code != 0 and "administrator" in (res.stdout + res.stderr).lower():
                raise InsufficientPrivilegesError("Administrator privileges required for SFC/DISM.")
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
                exit_code=res.exit_code,
                summary="Completed SFC integrity check.",
                output={"stdout": res.stdout.strip()},
            )
        raise UnsupportedCapabilityError(f"Action '{action.action}' unsupported by WindowsAdapter.")

    async def read_file(self, path: str) -> str:
        if self.device.connection_method == ConnectionMethod.LOCAL:
            return Path(path).read_text(encoding="utf-8")
        res = await self._transport.run_ps(f"Get-Content -Raw -LiteralPath '{path.replace(chr(39), chr(39)*2)}'")
        if res.exit_code != 0:
            raise ExecutionError(f"Failed to read file {path}: {res.stderr}")
        return res.stdout

    async def write_file(self, path: str, content: str) -> bool:
        if self.device.connection_method == ConnectionMethod.LOCAL:
            Path(path).write_text(content, encoding="utf-8")
            return True
        escaped_path = path.replace("'", "''")
        escaped_content = content.replace("'", "''")
        res = await self._transport.run_ps(
            f"Set-Content -LiteralPath '{escaped_path}' -Value '{escaped_content}' -Encoding UTF8"
        )
        return res.exit_code == 0

    async def list_installed_software(self) -> list[SoftwarePackage]:
        script = (
            "Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*, "
            "HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*, "
            "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* -ErrorAction SilentlyContinue | "
            "Where-Object { $_.DisplayName } | "
            "Select-Object -First 100 DisplayName, DisplayVersion, Publisher | "
            "ConvertTo-Json -Compress"
        )
        res = await self._transport.run_ps(script, timeout=20)
        if res.exit_code != 0:
            raise ExecutionError(f"Failed to list Windows software: {res.stderr}")
        items = _parse_json_output(res.stdout)
        if isinstance(items, dict):
            items = [items]
        return [
            SoftwarePackage(
                name=item.get("DisplayName", "unknown"),
                package_id=item.get("DisplayName", "unknown"),
                version=item.get("DisplayVersion") or "unknown",
                source="windows_registry",
            )
            for item in items
        ]

    async def install_software(self, package_id: str, source: str | None = None) -> ActionResult:
        pkg = validate_safe_token(package_id, "WinGet package ID")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        cmd = (
            f"winget install --id {pkg} --exact --silent "
            "--accept-source-agreements --accept-package-agreements"
        )
        res = await self._transport.run_ps(cmd, timeout=300)
        return ActionResult(
            task_id=task_id,
            action="install_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Installed {pkg} via WinGet." if res.exit_code == 0 else "",
            error=res.stderr.strip() or res.stdout.strip() if res.exit_code != 0 else None,
            rollback_available=True,
        )

    async def uninstall_software(self, package_id: str) -> ActionResult:
        pkg = validate_safe_token(package_id, "WinGet package ID")
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        res = await self._transport.run_ps(f"winget uninstall --id {pkg} --exact --silent", timeout=180)
        return ActionResult(
            task_id=task_id,
            action="uninstall_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Uninstalled {pkg}." if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def update_software(self, package_id: str | None = None) -> ActionResult:
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if package_id:
            pkg = validate_safe_token(package_id, "WinGet package ID")
            cmd = f"winget upgrade --id {pkg} --exact --silent --accept-source-agreements --accept-package-agreements"
        else:
            cmd = "winget upgrade --all --silent --accept-source-agreements --accept-package-agreements"
        res = await self._transport.run_ps(cmd, timeout=300)
        return ActionResult(
            task_id=task_id,
            action="update_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary="WinGet upgrade completed." if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def get_hardware_inventory(self) -> list[HardwareDevice]:
        script = (
            "Get-PnpDevice | Select-Object -First 150 FriendlyName, Class, Manufacturer, InstanceId, Status, Problem | "
            "ConvertTo-Json -Compress"
        )
        res = await self._transport.run_ps(script, timeout=20)
        if res.exit_code != 0:
            raise ExecutionError(f"Failed to query PnP devices: {res.stderr}")
        items = _parse_json_output(res.stdout)
        if isinstance(items, dict):
            items = [items]
        devices: list[HardwareDevice] = []
        for item in items:
            if not item.get("FriendlyName"):
                continue
            prob = item.get("Problem")
            devices.append(
                HardwareDevice(
                    name=item["FriendlyName"],
                    device_class=item.get("Class") or "Unknown",
                    manufacturer=item.get("Manufacturer"),
                    hardware_id=item.get("InstanceId"),
                    status=item.get("Status") or "Unknown",
                    error_code=str(prob) if prob and str(prob) != "CM_PROB_NONE" else None,
                )
            )
        return devices

    async def get_driver_inventory(self) -> list[DriverInfo]:
        script = (
            "Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.DeviceName } | "
            "Select-Object -First 150 DeviceName, HardwareID, InfName, DriverProviderName, DriverVersion, DriverDate, IsSigned | "
            "ConvertTo-Json -Compress"
        )
        res = await self._transport.run_ps(script, timeout=25)
        if res.exit_code != 0:
            raise ExecutionError(f"Failed to query driver inventory: {res.stderr}")
        items = _parse_json_output(res.stdout)
        if isinstance(items, dict):
            items = [items]
        return [
            DriverInfo(
                device_name=item["DeviceName"],
                hardware_id=item.get("HardwareID"),
                inf_name=item.get("InfName"),
                provider=item.get("DriverProviderName"),
                version=item.get("DriverVersion"),
                date=str(item.get("DriverDate")) if item.get("DriverDate") else None,
                signed=item.get("IsSigned"),
            )
            for item in items
        ]

    async def get_logs(self, source: str = "System", limit: int = 50) -> list[str]:
        safe_src = validate_safe_token(source, "event log name")
        safe_limit = max(1, min(limit, 200))
        script = (
            f"Get-WinEvent -LogName '{safe_src}' -MaxEvents {safe_limit} -ErrorAction SilentlyContinue | "
            "ForEach-Object { \"$($_.TimeCreated) [$($_.LevelDisplayName)] $($_.ProviderName): $($_.Message -replace '\\r?\\n',' ')\" }"
        )
        res = await self._transport.run_ps(script, timeout=20)
        return [ln for ln in res.stdout.splitlines() if ln.strip()]

    async def run_diagnostics(self, category: str = "general") -> list[DiagnosticFinding]:
        findings: list[DiagnosticFinding] = []
        if category in {"general", "storage", "disk"}:
            disk_res = await self._transport.run_ps(
                "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | "
                "Select-Object DeviceID, @{N='SizeGB';E={[math]::Round($_.Size/1GB,1)}}, "
                "@{N='FreeGB';E={[math]::Round($_.FreeSpace/1GB,1)}} | ConvertTo-Json -Compress"
            )
            if disk_res.exit_code == 0 and disk_res.stdout.strip():
                disks = _parse_json_output(disk_res.stdout)
                if isinstance(disks, dict):
                    disks = [disks]
                for d in disks:
                    size = d.get("SizeGB") or 1
                    free = d.get("FreeGB") or 0
                    pct_free = (free / size) * 100
                    sev = Severity.HIGH if pct_free < 10 else (Severity.MEDIUM if pct_free < 20 else Severity.INFO)
                    findings.append(
                        DiagnosticFinding(
                            category="storage",
                            finding=f"Drive {d.get('DeviceID')} has {free} GB free of {size} GB ({pct_free:.1f}% free)",
                            evidence=[json.dumps(d)],
                            severity=sev,
                            probable_cause="Low disk space" if pct_free < 20 else "Healthy free space",
                            confidence=ConfidenceLevel.CONFIRMED,
                            recommended_action="Run Disk Cleanup or free space" if pct_free < 20 else "None",
                        )
                    )

        if category in {"general", "drivers", "hardware", "touchpad", "bluetooth", "wifi"}:
            pnp_res = await self._transport.run_ps(
                "Get-PnpDevice | Where-Object { $_.Status -ne 'OK' -and $_.Status -ne 'Unknown' } | "
                "Select-Object FriendlyName, Class, Status, Problem | ConvertTo-Json -Compress"
            )
            if pnp_res.exit_code == 0 and pnp_res.stdout.strip():
                errs = _parse_json_output(pnp_res.stdout)
                if isinstance(errs, dict):
                    errs = [errs]
                for e in errs:
                    findings.append(
                        DiagnosticFinding(
                            category="drivers",
                            finding=f"Device '{e.get('FriendlyName')}' status is {e.get('Status')}",
                            evidence=[json.dumps(e)],
                            severity=Severity.HIGH,
                            probable_cause=f"PnP problem code: {e.get('Problem')}",
                            confidence=ConfidenceLevel.HIGH,
                            recommended_action="Inspect driver version, event logs, and consider driver reinstall or device reset.",
                            required_permission="administrator",
                            expected_risk=RiskLevel.MEDIUM,
                        )
                    )
        return findings

    async def verify_operation(self, action: PlannedAction, result: ActionResult) -> VerificationResult:
        if action.action == "install_software":
            pkg = validate_safe_token(action.parameters["package"], "WinGet package ID")
            res = await self._transport.run_ps(f"winget list --id {pkg} --exact", timeout=20)
            ok = res.exit_code == 0 and pkg.lower() in res.stdout.lower()
            return VerificationResult(
                verified=ok,
                method="winget_list_check",
                evidence={"package": pkg, "exit_code": res.exit_code},
                notes=f"Verified {pkg} via WinGet." if ok else f"{pkg} not found in WinGet list.",
            )
        return VerificationResult(
            verified=result.status == ActionStatus.SUCCEEDED,
            method="powershell_exit_status",
            evidence={"exit_code": result.exit_code},
        )

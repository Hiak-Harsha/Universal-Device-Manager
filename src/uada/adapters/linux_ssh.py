"""Linux SSH device adapter."""

from __future__ import annotations

import shlex
import uuid

from uada.adapters.base import DeviceAdapter
from uada.adapters.ssh_transport import AsyncSSHTransport, SSHTransport, validate_safe_token
from uada.core.enums import (
    ActionStatus,
    ConfidenceLevel,
    DeviceStatus,
    Platform,
    RiskLevel,
    Severity,
)
from uada.core.exceptions import (
    DeviceOfflineError,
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


class LinuxSSHAdapter(DeviceAdapter):
    """Manages Linux hosts over SSH (Tailscale or LAN)."""

    platform = Platform.LINUX

    def __init__(
        self,
        device: DeviceRecord,
        secret_store: SecretStore | None = None,
        transport: SSHTransport | None = None,
    ) -> None:
        super().__init__(device)
        self._secrets = secret_store or SecretStore()
        self._transport: SSHTransport = transport or AsyncSSHTransport()
        self._pkg_manager: str | None = None

    async def connect(self) -> DeviceStatus:
        if not self.device.host or not self.device.username:
            raise ExecutionError(f"Linux device '{self.device.id}' is missing host or username.")
        password = self._secrets.get_device_credential(self.device.id, "ssh_password")
        await self._transport.connect(
            host=self.device.host,
            port=self.device.port or 22,
            username=self.device.username,
            password=password,
        )
        self._connected = True
        return DeviceStatus.ONLINE

    async def disconnect(self) -> None:
        await self._transport.disconnect()
        self._connected = False

    async def get_status(self) -> DeviceStatus:
        if not self._connected:
            return DeviceStatus.DISCONNECTED
        try:
            res = await self._transport.run("echo ok", timeout=5)
            return DeviceStatus.ONLINE if res.exit_code == 0 else DeviceStatus.ERROR
        except DeviceOfflineError:
            self._connected = False
            return DeviceStatus.OFFLINE

    async def _detect_pkg_manager(self) -> str | None:
        if self._pkg_manager is not None:
            return self._pkg_manager
        for mgr in ("apt-get", "dnf"):
            res = await self._transport.run(f"command -v {mgr}")
            if res.exit_code == 0 and res.stdout.strip():
                self._pkg_manager = "apt" if mgr == "apt-get" else "dnf"
                return self._pkg_manager
        return None

    async def get_system_information(self) -> SystemInfo:
        res = await self._transport.run(
            "hostname && uname -m && uname -r && nproc && "
            "grep -E '^(NAME|VERSION_ID)=' /etc/os-release 2>/dev/null || true"
        )
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        hostname = lines[0] if len(lines) > 0 else self.device.name
        arch = lines[1] if len(lines) > 1 else "unknown"
        kernel = lines[2] if len(lines) > 2 else None
        cores = int(lines[3]) if len(lines) > 3 and lines[3].isdigit() else None
        os_name = "Linux"
        os_version = "unknown"
        for ln in lines[4:]:
            if ln.startswith("NAME="):
                os_name = ln.split("=", 1)[1].strip('"')
            elif ln.startswith("VERSION_ID="):
                os_version = ln.split("=", 1)[1].strip('"')
        return SystemInfo(
            hostname=hostname,
            platform=Platform.LINUX,
            os_name=os_name,
            os_version=os_version,
            architecture=arch,
            kernel_version=kernel,
            cpu_cores=cores,
        )

    async def discover_capabilities(self) -> DeviceCapabilities:
        probes = {
            "apt": "command -v apt-get",
            "dnf": "command -v dnf",
            "systemctl": "command -v systemctl",
            "journalctl": "command -v journalctl",
            "lsblk": "command -v lsblk",
            "smartctl": "command -v smartctl",
            "nmcli": "command -v nmcli",
            "lspci": "command -v lspci",
        }
        available: dict[str, bool] = {}
        for name, cmd in probes.items():
            res = await self._transport.run(cmd)
            available[name] = res.exit_code == 0 and bool(res.stdout.strip())

        has_pkg = available["apt"] or available["dnf"]
        caps = {
            "get_system_information": CapabilityDeclaration(operation="get_system_information", supported=True),
            "read_file": CapabilityDeclaration(operation="read_file", supported=True),
            "write_file": CapabilityDeclaration(operation="write_file", supported=True, requires_admin=False),
            "list_installed_software": CapabilityDeclaration(
                operation="list_installed_software", supported=has_pkg, dependencies=["apt or dnf"]
            ),
            "install_software": CapabilityDeclaration(
                operation="install_software", supported=has_pkg, requires_admin=True, dependencies=["apt or dnf"]
            ),
            "uninstall_software": CapabilityDeclaration(
                operation="uninstall_software", supported=has_pkg, requires_admin=True, dependencies=["apt or dnf"]
            ),
            "update_software": CapabilityDeclaration(
                operation="update_software", supported=has_pkg, requires_admin=True, dependencies=["apt or dnf"]
            ),
            "get_hardware_inventory": CapabilityDeclaration(
                operation="get_hardware_inventory", supported=available["lspci"] or available["lsblk"]
            ),
            "get_driver_inventory": CapabilityDeclaration(operation="get_driver_inventory", supported=True),
            "get_logs": CapabilityDeclaration(
                operation="get_logs", supported=available["journalctl"], dependencies=["journalctl"]
            ),
            "run_diagnostics": CapabilityDeclaration(operation="run_diagnostics", supported=True),
            "verify_operation": CapabilityDeclaration(operation="verify_operation", supported=True),
        }
        missing = [k for k, v in available.items() if not v]
        return DeviceCapabilities(platform=Platform.LINUX, capabilities=caps, missing_dependencies=missing)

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
        if action.action == "write_file":
            ok = await self.write_file(action.parameters["path"], action.parameters["content"])
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED if ok else ActionStatus.FAILED,
                summary=f"Wrote {action.parameters['path']}",
                rollback_available=True,
            )
        if action.action == "restart_service":
            svc = validate_safe_token(action.parameters["service"], "service name")
            cmd_res = await self._transport.run(f"sudo -n systemctl restart {shlex.quote(svc)}")
            if cmd_res.exit_code != 0:
                if "password is required" in cmd_res.stderr.lower():
                    raise InsufficientPrivilegesError("Passwordless sudo required to restart service.")
                raise ExecutionError(f"Failed to restart service {svc}: {cmd_res.stderr}")
            return ActionResult(
                task_id=task_id,
                action=action.action,
                target=self.device.id,
                status=ActionStatus.SUCCEEDED,
                summary=f"Restarted systemd unit {svc}.",
            )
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
        raise UnsupportedCapabilityError(f"Action '{action.action}' is not supported by LinuxSSHAdapter.")

    async def read_file(self, path: str) -> str:
        return await self._transport.read_text(path)

    async def write_file(self, path: str, content: str) -> bool:
        await self._transport.write_text(path, content)
        return True

    async def list_installed_software(self) -> list[SoftwarePackage]:
        mgr = await self._detect_pkg_manager()
        packages: list[SoftwarePackage] = []
        if mgr == "apt":
            res = await self._transport.run("dpkg-query -W -f='${Package}\\t${Version}\\n'")
            for ln in res.stdout.splitlines():
                if "\t" in ln:
                    pkg, ver = ln.split("\t", 1)
                    packages.append(SoftwarePackage(name=pkg, package_id=pkg, version=ver, source="apt"))
        elif mgr == "dnf":
            res = await self._transport.run("rpm -qa --qf '%{NAME}\\t%{VERSION}-%{RELEASE}\\n'")
            for ln in res.stdout.splitlines():
                if "\t" in ln:
                    pkg, ver = ln.split("\t", 1)
                    packages.append(SoftwarePackage(name=pkg, package_id=pkg, version=ver, source="dnf"))
        else:
            raise UnsupportedCapabilityError("No supported package manager (apt/dnf) detected.")
        return packages

    async def install_software(self, package_id: str, source: str | None = None) -> ActionResult:
        pkg = validate_safe_token(package_id, "package name")
        mgr = await self._detect_pkg_manager()
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if mgr == "apt":
            cmd = f"sudo -n DEBIAN_FRONTEND=noninteractive apt-get install -y {shlex.quote(pkg)}"
        elif mgr == "dnf":
            cmd = f"sudo -n dnf install -y {shlex.quote(pkg)}"
        else:
            raise UnsupportedCapabilityError("No supported package manager (apt/dnf) detected.")

        res = await self._transport.run(cmd, timeout=180)
        if res.exit_code != 0:
            if "password is required" in res.stderr.lower():
                raise InsufficientPrivilegesError("sudo privileges required for package installation.")
            return ActionResult(
                task_id=task_id,
                action="install_software",
                target=self.device.id,
                status=ActionStatus.FAILED,
                exit_code=res.exit_code,
                error=res.stderr.strip() or res.stdout.strip(),
            )
        return ActionResult(
            task_id=task_id,
            action="install_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED,
            summary=f"Installed {pkg} via {mgr}.",
            rollback_available=True,
        )

    async def uninstall_software(self, package_id: str) -> ActionResult:
        pkg = validate_safe_token(package_id, "package name")
        mgr = await self._detect_pkg_manager()
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if mgr == "apt":
            cmd = f"sudo -n apt-get remove -y {shlex.quote(pkg)}"
        elif mgr == "dnf":
            cmd = f"sudo -n dnf remove -y {shlex.quote(pkg)}"
        else:
            raise UnsupportedCapabilityError("No supported package manager (apt/dnf) detected.")
        res = await self._transport.run(cmd, timeout=180)
        return ActionResult(
            task_id=task_id,
            action="uninstall_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary=f"Removed {pkg}" if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def update_software(self, package_id: str | None = None) -> ActionResult:
        mgr = await self._detect_pkg_manager()
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if mgr == "apt":
            if package_id:
                pkg = validate_safe_token(package_id, "package name")
                cmd = f"sudo -n apt-get update && sudo -n DEBIAN_FRONTEND=noninteractive apt-get install --only-upgrade -y {shlex.quote(pkg)}"
            else:
                cmd = "sudo -n apt-get update && sudo -n DEBIAN_FRONTEND=noninteractive apt-get upgrade -y"
        elif mgr == "dnf":
            if package_id:
                pkg = validate_safe_token(package_id, "package name")
                cmd = f"sudo -n dnf upgrade -y {shlex.quote(pkg)}"
            else:
                cmd = "sudo -n dnf upgrade -y"
        else:
            raise UnsupportedCapabilityError("No supported package manager (apt/dnf) detected.")
        res = await self._transport.run(cmd, timeout=300)
        return ActionResult(
            task_id=task_id,
            action="update_software",
            target=self.device.id,
            status=ActionStatus.SUCCEEDED if res.exit_code == 0 else ActionStatus.FAILED,
            exit_code=res.exit_code,
            summary="Package update completed." if res.exit_code == 0 else "",
            error=res.stderr.strip() if res.exit_code != 0 else None,
        )

    async def get_hardware_inventory(self) -> list[HardwareDevice]:
        res = await self._transport.run("lspci -mm 2>/dev/null || lsblk -d -o NAME,MODEL,VENDOR -n")
        devices: list[HardwareDevice] = []
        for ln in res.stdout.splitlines():
            if ln.strip():
                devices.append(HardwareDevice(name=ln.strip(), device_class="PCI/Block"))
        return devices

    async def get_driver_inventory(self) -> list[DriverInfo]:
        res = await self._transport.run("lsmod | tail -n +2 | awk '{print $1}'")
        drivers: list[DriverInfo] = []
        for mod in res.stdout.splitlines():
            if mod.strip():
                drivers.append(DriverInfo(device_name=mod.strip(), provider="Linux Kernel", status="loaded"))
        return drivers

    async def get_logs(self, source: str = "system", limit: int = 50) -> list[str]:
        safe_limit = max(1, min(limit, 500))
        res = await self._transport.run(f"journalctl -n {safe_limit} --no-pager 2>/dev/null || tail -n {safe_limit} /var/log/syslog")
        return res.stdout.splitlines()

    async def run_diagnostics(self, category: str = "general") -> list[DiagnosticFinding]:
        findings: list[DiagnosticFinding] = []
        df_res = await self._transport.run("df -P / | tail -n 1")
        if df_res.exit_code == 0 and df_res.stdout.strip():
            parts = df_res.stdout.split()
            use_pct = int(parts[4].rstrip("%")) if len(parts) >= 5 and parts[4].rstrip("%").isdigit() else 0
            sev = Severity.HIGH if use_pct >= 90 else (Severity.MEDIUM if use_pct >= 80 else Severity.INFO)
            findings.append(
                DiagnosticFinding(
                    category="storage",
                    finding=f"Root filesystem usage is {use_pct}%",
                    evidence=[df_res.stdout.strip()],
                    severity=sev,
                    probable_cause="Disk space nearing capacity" if use_pct >= 80 else "Normal utilization",
                    confidence=ConfidenceLevel.CONFIRMED,
                    recommended_action="Clean package cache or expand volume" if use_pct >= 80 else "None",
                    expected_risk=RiskLevel.LOW,
                )
            )

        svc_res = await self._transport.run("systemctl --failed --no-legend --no-pager 2>/dev/null || true")
        failed_units = [ln.strip() for ln in svc_res.stdout.splitlines() if ln.strip()]
        if failed_units:
            findings.append(
                DiagnosticFinding(
                    category="services",
                    finding=f"{len(failed_units)} systemd unit(s) in failed state",
                    evidence=failed_units,
                    severity=Severity.HIGH,
                    probable_cause="Service crash or misconfiguration",
                    confidence=ConfidenceLevel.HIGH,
                    recommended_action="Inspect `journalctl -u <unit>` before restarting",
                    expected_risk=RiskLevel.MEDIUM,
                )
            )
        return findings

    async def verify_operation(self, action: PlannedAction, result: ActionResult) -> VerificationResult:
        if action.action == "install_software":
            pkg = validate_safe_token(action.parameters["package"], "package name")
            mgr = await self._detect_pkg_manager()
            cmd = f"dpkg -s {shlex.quote(pkg)}" if mgr == "apt" else f"rpm -q {shlex.quote(pkg)}"
            res = await self._transport.run(cmd)
            ok = res.exit_code == 0
            return VerificationResult(
                verified=ok,
                method=f"{mgr}_package_query",
                evidence={"package": pkg, "exit_code": res.exit_code},
                notes=f"Package {pkg} verified installed." if ok else f"Package {pkg} not found after install.",
            )
        return VerificationResult(
            verified=result.status == ActionStatus.SUCCEEDED,
            method="command_exit_status",
            evidence={"exit_code": result.exit_code},
            notes="Verified via command exit status.",
        )

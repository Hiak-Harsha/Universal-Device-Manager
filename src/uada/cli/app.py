"""Typer + Rich CLI entrypoint (`udm`) for UADA."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from uada import __version__
from uada.adapters.factory import AdapterFactory
from uada.core.config import get_settings
from uada.core.enums import ConnectionMethod, OperatingMode, Platform
from uada.core.exceptions import UADAError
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
from uada.services.config_sync import ConfigSyncService
from uada.services.diagnostics import DiagnosticsService
from uada.services.driver_repair import DriverRepairService
from uada.services.enrollment import EnrollmentService, check_local_prerequisites
from uada.services.screen_time import ScreenTimeService
from uada.services.software import SoftwareService

app = typer.Typer(
    name="udm",
    help="Universal AI Device Administrator (UADA) CLI.",
    no_args_is_help=True,
)
devices_app = typer.Typer(help="Enroll, inspect, connect, and manage devices.")
software_app = typer.Typer(help="List, install, update, uninstall, and compare software.")
diagnostics_app = typer.Typer(help="Run diagnostics and inspect hardware/driver inventory.")
repair_app = typer.Typer(help="Diagnose and repair driver/hardware issues.")
config_app = typer.Typer(help="Diff, apply, and rollback desired-state configurations.")
focus_app = typer.Typer(help="Monitor and enforce daily app screen-time limits on Android.")
security_app = typer.Typer(help="Security posture, operating mode, and revocation controls.")

app.add_typer(devices_app, name="devices")
app.add_typer(software_app, name="software")
app.add_typer(diagnostics_app, name="diagnostics")
app.add_typer(repair_app, name="repair")
app.add_typer(config_app, name="config")
app.add_typer(focus_app, name="focus")
app.add_typer(security_app, name="security")

console = Console()


async def _open_db() -> Database:
    settings = get_settings()
    db = Database(settings.database_url)
    await db.init_models()
    return db


def _print_json(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


@app.command("status")
def cmd_status(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Show UADA control plane status, local prerequisites, and device summary."""

    async def _run() -> dict[str, Any]:
        settings = get_settings()
        db = await _open_db()
        try:
            async with db.session() as sess:
                devs = await DeviceRepository(sess).list_all()
            prereqs = check_local_prerequisites()
            return {
                "version": __version__,
                "operating_mode": settings.operating_mode.value,
                "database_path": str(settings.resolved_db_path),
                "device_count": len(devs),
                "online_count": sum(1 for d in devs if d.status.value == "online"),
                "prerequisites": prereqs,
            }
        finally:
            await db.close()

    info = asyncio.run(_run())
    if json_output:
        _print_json(info)
        return

    console.print(
        Panel.fit(
            f"[bold cyan]UADA Control Plane v{info['version']}[/bold cyan]\n"
            f"Operating Mode: [bold]{info['operating_mode']}[/bold]\n"
            f"Database: {info['database_path']}\n"
            f"Devices: {info['device_count']} registered ({info['online_count']} online)",
            title="System Status",
        )
    )
    table = Table(title="Local Host Prerequisites")
    table.add_column("Tool", style="cyan")
    table.add_column("Available")
    for tool, ok in info["prerequisites"].items():
        table.add_row(tool, "[green]YES[/green]" if ok else "[yellow]NO[/yellow]")
    console.print(table)


@devices_app.command("list")
def cmd_devices_list(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """List all registered devices."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                return await DeviceRepository(sess).list_all()
        finally:
            await db.close()

    devices = asyncio.run(_run())
    if json_output:
        _print_json([d.model_dump(mode="json") for d in devices])
        return

    if not devices:
        console.print("[yellow]No devices registered. Run `udm devices enroll` to add one.[/yellow]")
        return

    table = Table(title="Registered Devices")
    table.add_column("ID", style="cyan")
    table.add_column("Name")
    table.add_column("Platform")
    table.add_column("Method")
    table.add_column("Target")
    table.add_column("Status")
    table.add_column("Approved")
    for d in devices:
        target = d.host or d.serial or "-"
        status_style = "green" if d.status.value == "online" else ("red" if d.revoked else "yellow")
        table.add_row(
            d.id,
            d.name,
            d.platform.value,
            d.connection_method.value,
            target,
            f"[{status_style}]{d.status.value}[/{status_style}]",
            "yes" if d.approved else "no",
        )
    console.print(table)


@devices_app.command("enroll")
def cmd_devices_enroll(
    device_id: str | None = typer.Option(None, "--id", help="Unique device ID (e.g. linux_01)."),
    name: str | None = typer.Option(None, "--name", help="Human-readable device name."),
    platform: Platform | None = typer.Option(None, "--platform", help="Target platform."),
    connection_method: ConnectionMethod | None = typer.Option(None, "--method", help="Connection method."),
    host: str | None = typer.Option(None, "--host", help="IP or hostname (for SSH/WinRM)."),
    port: int | None = typer.Option(None, "--port", help="Port number."),
    username: str | None = typer.Option(None, "--username", help="Login username."),
    serial: str | None = typer.Option(None, "--serial", help="ADB device serial."),
    skip_test: bool = typer.Option(False, "--skip-test", help="Register without live connection test."),
    approve: bool = typer.Option(False, "--approve", help="Approve enrollment non-interactively."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Guided assistant to enroll a new device."""
    if platform is None:
        raw_p = typer.prompt("Platform (windows/linux/macos/android/mock)", default="linux")
        platform = Platform(raw_p.strip().lower())

    if not json_output:
        console.print(Panel("\n".join(EnrollmentService.get_setup_instructions(platform)), title=f"{platform.value.upper()} Setup Guide"))

    if connection_method is None:
        default_method = {
            Platform.WINDOWS: "ssh",
            Platform.LINUX: "ssh",
            Platform.MACOS: "ssh",
            Platform.ANDROID: "adb_usb",
            Platform.MOCK: "mock",
        }[platform]
        connection_method = ConnectionMethod(typer.prompt("Connection method", default=default_method))

    if device_id is None:
        device_id = typer.prompt("Device ID (e.g. dev_01)")
    if name is None:
        name = typer.prompt("Device name", default=device_id)
    if platform in {Platform.WINDOWS, Platform.LINUX, Platform.MACOS} and host is None:
        if connection_method != ConnectionMethod.LOCAL:
            host = typer.prompt("Target host / Tailscale IP")
            username = username or typer.prompt("Username")
    if platform == Platform.ANDROID and serial is None and connection_method != ConnectionMethod.MOCK:
        serial = typer.prompt("ADB serial (or IP:port for wireless)", default="") or None

    req = EnrollmentRequest(
        id=device_id,
        name=name,
        platform=platform,
        connection_method=connection_method,
        host=host,
        port=port,
        username=username,
        serial=serial,
    )

    if not approve and not json_output:
        approve = typer.confirm(f"Verify and approve enrollment for '{device_id}'?", default=True)

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = EnrollmentService(DeviceRepository(sess), AdapterFactory())
                return await svc.enroll(req, approve=approve, test_connection=not skip_test)
        finally:
            await db.close()

    try:
        dev = asyncio.run(_run())
    except UADAError as exc:
        console.print(f"[red]Enrollment failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        _print_json(dev.model_dump(mode="json"))
    else:
        console.print(f"[green]Enrolled device '{dev.id}'[/green] (status={dev.status.value}, approved={dev.approved})")


@devices_app.command("inspect")
def cmd_devices_inspect(
    device_id: str,
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Inspect a registered device's metadata and capabilities."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                return await DeviceRepository(sess).get(device_id)
        finally:
            await db.close()

    try:
        dev = asyncio.run(_run())
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    if json_output:
        _print_json(dev.model_dump(mode="json"))
        return

    console.print(Panel.fit(dev.model_dump_json(indent=2), title=f"Device: {dev.id}"))


@devices_app.command("connect")
def cmd_devices_connect(device_id: str) -> None:
    """Test connectivity and refresh system info/capabilities for a device."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = EnrollmentService(DeviceRepository(sess), AdapterFactory())
                return await svc.connect_device(device_id)
        finally:
            await db.close()

    try:
        dev = asyncio.run(_run())
        console.print(f"[green]Connected to '{dev.id}'[/green] (status={dev.status.value})")
    except UADAError as exc:
        console.print(f"[red]Connection failed:[/red] {exc}")
        raise typer.Exit(code=1)


@devices_app.command("disconnect")
def cmd_devices_disconnect(device_id: str) -> None:
    """Mark a device as disconnected."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = EnrollmentService(DeviceRepository(sess), AdapterFactory())
                return await svc.disconnect_device(device_id)
        finally:
            await db.close()

    try:
        dev = asyncio.run(_run())
        console.print(f"[yellow]Disconnected '{dev.id}'[/yellow]")
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@devices_app.command("revoke")
def cmd_devices_revoke(device_id: str) -> None:
    """Revoke authorization and purge stored credentials for a device."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = EnrollmentService(DeviceRepository(sess), AdapterFactory())
                return await svc.revoke_device(device_id)
        finally:
            await db.close()

    try:
        dev = asyncio.run(_run())
        console.print(f"[red]Revoked device '{dev.id}'[/red] and purged stored credentials.")
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@app.command("history")
def cmd_history(
    limit: int = typer.Option(20, "--limit", help="Maximum audit records to display."),
    device_id: str | None = typer.Option(None, "--device", help="Filter by device ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Display audit history."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                return await AuditRepository(sess).list_recent(limit=limit, device_id=device_id)
        finally:
            await db.close()

    records = asyncio.run(_run())
    if json_output:
        _print_json([r.model_dump(mode="json") for r in records])
        return

    if not records:
        console.print("[dim]No audit records yet.[/dim]")
        return

    table = Table(title="Audit History")
    table.add_column("Task ID", style="cyan")
    table.add_column("Device")
    table.add_column("Action")
    table.add_column("Approval")
    table.add_column("Result")
    for r in records:
        table.add_row(r.task_id, r.target_device, r.actual_action, r.approval_status.value, r.result.value)
    console.print(table)


@security_app.command("status")
def cmd_security_status(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Show active security mode and policy posture."""
    settings = get_settings()
    data = {
        "operating_mode": settings.operating_mode.value,
        "allowlist_enforced": True,
        "arbitrary_llm_shell_blocked": True,
        "secret_backend": "OS keyring / SecretStore",
    }
    if json_output:
        _print_json(data)
    else:
        console.print(Panel.fit(json.dumps(data, indent=2), title="Security Status"))


@security_app.command("mode")
def cmd_security_mode(mode: OperatingMode) -> None:
    """Set and persist UADA operating mode (diagnostic, assisted, autonomous)."""
    settings = get_settings()
    settings.policy_config_path.write_text(
        json.dumps({"operating_mode": mode.value}, indent=2),
        encoding="utf-8",
    )
    console.print(f"[green]Operating mode set to '{mode.value}'[/green]")


@software_app.command("list")
def cmd_software_list(
    device_id: str,
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """List installed software on a device."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = SoftwareService(DeviceRepository(sess), AuditRepository(sess), AdapterFactory())
                return await svc.list_installed(device_id)
        finally:
            await db.close()

    try:
        pkgs = asyncio.run(_run())
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    if json_output:
        _print_json([p.model_dump(mode="json") for p in pkgs])
        return
    table = Table(title=f"Installed Software ({device_id})")
    table.add_column("Name", style="cyan")
    table.add_column("Package ID")
    table.add_column("Version")
    table.add_column("Source")
    for p in pkgs:
        table.add_row(p.name, p.package_id, p.version, p.source)
    console.print(table)


@software_app.command("install")
def cmd_software_install(
    device_id: str,
    package: str,
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve installation non-interactively."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Plan, approve, install, and verify a software package."""

    async def _plan():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = SoftwareService(DeviceRepository(sess), AuditRepository(sess), AdapterFactory())
                return await svc.plan_install(device_id, package)
        finally:
            await db.close()

    try:
        plan = asyncio.run(_plan())
    except UADAError as exc:
        console.print(f"[red]Planning failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if not json_output:
        console.print(
            Panel.fit(
                f"Target: {plan.device.id} ({plan.device.platform.value})\n"
                f"Package: {plan.resolved_package}\n"
                f"Source: {plan.source}\n"
                f"Already Installed: {plan.already_installed}",
                title="Installation Plan",
            )
        )
    settings = get_settings()
    approved = (
        yes
        or settings.operating_mode == OperatingMode.AUTONOMOUS
        or (not json_output and typer.confirm("Approve and execute installation?", default=False))
    )

    async def _apply():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = SoftwareService(DeviceRepository(sess), AuditRepository(sess), AdapterFactory())
                return await svc.apply_install(plan, approved=approved, user_request=f"udm software install {device_id} {package}")
        finally:
            await db.close()

    try:
        res = asyncio.run(_apply())
    except UADAError as exc:
        console.print(f"[red]Installation failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        _print_json(res.model_dump(mode="json"))
    else:
        console.print(f"[green]{res.status.value}[/green]: {res.summary or res.error}")


@software_app.command("compare")
def cmd_software_compare(device_a: str, device_b: str) -> None:
    """Compare installed software between two devices."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = SoftwareService(DeviceRepository(sess), AuditRepository(sess), AdapterFactory())
                return await svc.compare_software(device_a, device_b)
        finally:
            await db.close()

    try:
        _print_json(asyncio.run(_run()))
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@diagnostics_app.command("run")
def cmd_diagnostics_run(
    device_id: str,
    category: str = typer.Option("general", "--category", help="Diagnostic category."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Run non-destructive diagnostics on a device."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = DiagnosticsService(DeviceRepository(sess), AdapterFactory())
                return await svc.run_diagnostics(device_id, category=category)
        finally:
            await db.close()

    try:
        findings = asyncio.run(_run())
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)

    if json_output:
        _print_json([f.model_dump(mode="json") for f in findings])
        return
    for f in findings:
        console.print(Panel.fit(f"[{f.severity.value.upper()}] {f.finding}\nCause: {f.probable_cause}\nAction: {f.recommended_action}", title=f.category))


@diagnostics_app.command("drivers")
def cmd_diagnostics_drivers(device_id: str) -> None:
    """Inspect driver inventory for a device."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = DiagnosticsService(DeviceRepository(sess), AdapterFactory())
                _, drivers = await svc.get_hardware_and_drivers(device_id)
                return drivers
        finally:
            await db.close()

    try:
        _print_json([d.model_dump(mode="json") for d in asyncio.run(_run())])
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@diagnostics_app.command("hardware")
def cmd_diagnostics_hardware(device_id: str) -> None:
    """Inspect hardware inventory for a device."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = DiagnosticsService(DeviceRepository(sess), AdapterFactory())
                hw, _ = await svc.get_hardware_and_drivers(device_id)
                return hw
        finally:
            await db.close()

    try:
        _print_json([h.model_dump(mode="json") for h in asyncio.run(_run())])
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@repair_app.command("diagnose")
def cmd_repair_diagnose(
    device_id: str,
    problem: str,
    category: str = typer.Option("touchpad", "--category", help="Hardware category."),
) -> None:
    """Diagnose a hardware/driver problem and rank possible root causes."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = DriverRepairService(
                    DeviceRepository(sess),
                    AuditRepository(sess),
                    SnapshotRepository(sess),
                    RepairHistoryRepository(sess),
                    AdapterFactory(),
                )
                return await svc.diagnose(device_id, problem, category=category)
        finally:
            await db.close()

    try:
        _print_json(asyncio.run(_run()).model_dump(mode="json"))
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@config_app.command("diff")
def cmd_config_diff(device_id: str, manifest_path: Path) -> None:
    """Compare desired YAML configuration manifest against actual device state."""
    yaml_text = manifest_path.read_text(encoding="utf-8")

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = ConfigSyncService(
                    DeviceRepository(sess),
                    AuditRepository(sess),
                    SnapshotRepository(sess),
                    AdapterFactory(),
                )
                manifest = svc.load_manifest(yaml_text)
                return await svc.diff(manifest, device_id)
        finally:
            await db.close()

    try:
        _print_json(asyncio.run(_run()).model_dump(mode="json"))
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@config_app.command("rollback")
def cmd_config_rollback(snapshot_id: str) -> None:
    """Rollback a configuration change using a recorded snapshot ID."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = ConfigSyncService(
                    DeviceRepository(sess),
                    AuditRepository(sess),
                    SnapshotRepository(sess),
                    AdapterFactory(),
                )
                await svc.rollback(snapshot_id)
        finally:
            await db.close()

    try:
        asyncio.run(_run())
        console.print(f"[green]Rolled back snapshot '{snapshot_id}' successfully.[/green]")
    except UADAError as exc:
        console.print(f"[red]Rollback failed:[/red] {exc}")
        raise typer.Exit(code=1)


@focus_app.command("enforce")
def cmd_focus_enforce(
    device_id: str,
    package: str = typer.Option("com.instagram.android", "--package", help="Android package ID."),
    limit: int = typer.Option(30, "--limit", help="Daily limit in minutes."),
) -> None:
    """Check daily usage and suspend the app if it meets or exceeds the threshold."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = ScreenTimeService(DeviceRepository(sess), AuditRepository(sess), AdapterFactory())
                return await svc.enforce_limit(device_id, package_id=package, limit_minutes=limit)
        finally:
            await db.close()

    try:
        st = asyncio.run(_run())
        _print_json(st.model_dump(mode="json"))
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@focus_app.command("unlock")
def cmd_focus_unlock(
    device_id: str,
    package: str = typer.Option("com.instagram.android", "--package", help="Android package ID."),
) -> None:
    """Unsuspend a previously locked app."""

    async def _run():
        db = await _open_db()
        try:
            async with db.session() as sess:
                svc = ScreenTimeService(DeviceRepository(sess), AuditRepository(sess), AdapterFactory())
                return await svc.unlock_package(device_id, package_id=package)
        finally:
            await db.close()

    try:
        st = asyncio.run(_run())
        console.print(f"[green]Unlock status for {package}: {st.value}[/green]")
    except UADAError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)


@app.command("ask")
def cmd_ask(
    request: str,
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve planned actions."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Plan and optionally execute a natural-language device administration request."""

    async def _run():
        settings = get_settings()
        db = await _open_db()
        try:
            async with db.session() as sess:
                orch = AIOrchestrator(
                    DeviceRepository(sess),
                    AuditRepository(sess),
                    AdapterFactory(),
                    PolicyEngine(mode=settings.operating_mode),
                    planner=create_planner(settings),
                )
                plan = await orch.plan_request(request)
                results = []
                for action in plan.actions:
                    approved = yes or (not action.approval_required)
                    results.append(await orch.execute_action(action, approved=approved, user_request=request))
                return plan, results
        finally:
            await db.close()

    try:
        plan, results = asyncio.run(_run())
        payload = {
            "intent": plan.intent,
            "explanation": plan.explanation,
            "results": [r.model_dump(mode="json") for r in results],
        }
        if json_output:
            _print_json(payload)
        else:
            console.print(Panel.fit(json.dumps(payload, indent=2, default=str), title="AI Orchestration Result"))
    except UADAError as exc:
        console.print(f"[red]Blocked/Failed:[/red] {exc}")
        raise typer.Exit(code=1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()

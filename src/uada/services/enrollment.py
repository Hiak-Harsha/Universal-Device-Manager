"""Guided device enrollment, lifecycle, and platform setup instructions."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime

from uada.adapters.factory import AdapterFactory
from uada.core.enums import DeviceStatus, Platform
from uada.core.exceptions import DeviceRevokedError
from uada.core.models import DeviceRecord, EnrollmentRequest
from uada.core.secrets import SecretStore
from uada.db.repository import DeviceRepository

PLATFORM_SETUP_GUIDES: dict[Platform, list[str]] = {
    Platform.WINDOWS: [
        "1. Install/enable Tailscale on both this controller and the target Windows device (recommended for remote access), or ensure both are on the same trusted LAN.",
        "2. On the target Windows device, enable OpenSSH Server (Settings -> System -> Optional Features -> OpenSSH Server) and start the 'sshd' service.",
        "3. Ensure your SSH public key is added to C:\\Users\\<user>\\.ssh\\authorized_keys (or C:\\ProgramData\\ssh\\administrators_authorized_keys for admin users).",
        "4. Verify WinGet is installed (`winget --version`) for package management.",
        "5. Never expose TCP port 22 or 5985 directly to the public internet; use Tailscale or a private LAN.",
    ],
    Platform.LINUX: [
        "1. Install Tailscale (recommended) or ensure both devices are on the same trusted LAN.",
        "2. On the target Linux machine, install and enable OpenSSH server (`sudo systemctl enable --now ssh`).",
        "3. Copy your SSH public key (`ssh-copy-id <user>@<host>`) and prefer key-based authentication over passwords.",
        "4. Ensure your user has `sudo` permissions for package/service operations if administrative tasks are planned.",
    ],
    Platform.MACOS: [
        "1. Install Tailscale (recommended) or ensure both devices are on the same trusted LAN.",
        "2. On the Mac, enable Remote Login (System Settings -> General -> Sharing -> Remote Login).",
        "3. Add your SSH public key to `~/.ssh/authorized_keys`.",
        "4. Install Homebrew (`brew`) if software management is desired.",
        "5. Note: macOS System Integrity Protection (SIP) and TCC privacy permissions are strictly respected.",
    ],
    Platform.ANDROID: [
        "1. Enable Developer Options on the Android device (Settings -> About Phone -> tap Build Number 7 times).",
        "2. Enable USB Debugging (and optionally Wireless Debugging on Android 11+).",
        "3. Connect the device via USB (or pair via `adb pair <ip>:<port>` for wireless debugging).",
        "4. Accept the 'Allow USB debugging' RSA fingerprint prompt on the Android screen.",
        "5. Note: Android operations are limited to non-root ADB capabilities unless the device explicitly grants further permissions.",
    ],
    Platform.MOCK: [
        "1. Mock platform selected for local simulation and testing. No physical prerequisites required.",
    ],
}


def check_local_prerequisites() -> dict[str, bool]:
    """Inspect local host for required/optional transport tools."""
    return {
        "ssh": shutil.which("ssh") is not None,
        "adb": shutil.which("adb") is not None,
        "tailscale": shutil.which("tailscale") is not None,
        "winget": shutil.which("winget") is not None,
        "scrcpy": shutil.which("scrcpy") is not None,
    }


class EnrollmentService:
    """Handles guided device enrollment, connectivity verification, and lifecycle."""

    def __init__(
        self,
        repo: DeviceRepository,
        factory: AdapterFactory,
        secret_store: SecretStore | None = None,
    ) -> None:
        self._repo = repo
        self._factory = factory
        self._secrets = secret_store or SecretStore()

    @staticmethod
    def get_setup_instructions(platform: Platform) -> list[str]:
        return PLATFORM_SETUP_GUIDES.get(platform, [])

    async def enroll(
        self,
        req: EnrollmentRequest,
        *,
        approve: bool = False,
        test_connection: bool = True,
        credential_secret: str | None = None,
        credential_name: str = "ssh_password",
    ) -> DeviceRecord:
        device = DeviceRecord(
            id=req.id,
            name=req.name,
            platform=req.platform,
            connection_method=req.connection_method,
            host=req.host,
            port=req.port,
            username=req.username,
            serial=req.serial,
            status=DeviceStatus.PENDING,
            approved=False,
            revoked=False,
            tags=req.tags,
        )

        if credential_secret:
            self._secrets.store_device_credential(device.id, credential_name, credential_secret)

        if test_connection:
            adapter = self._factory.create(device)
            status = await adapter.connect()
            device.status = status
            device.last_seen_at = datetime.now(UTC)
            try:
                device.system_info = await adapter.get_system_information()
                device.capabilities = await adapter.discover_capabilities()
            finally:
                await adapter.disconnect()

        device.approved = approve
        return await self._repo.upsert(device)

    async def connect_device(self, device_id: str) -> DeviceRecord:
        device = await self._repo.get(device_id)
        if device.revoked:
            raise DeviceRevokedError(f"Device '{device_id}' has been revoked and cannot connect.")
        adapter = self._factory.create(device)
        status = await adapter.connect()
        device.status = status
        device.last_seen_at = datetime.now(UTC)
        device.system_info = await adapter.get_system_information()
        device.capabilities = await adapter.discover_capabilities()
        await adapter.disconnect()
        return await self._repo.upsert(device)

    async def disconnect_device(self, device_id: str) -> DeviceRecord:
        device = await self._repo.get(device_id)
        device.status = DeviceStatus.DISCONNECTED
        return await self._repo.upsert(device)

    async def revoke_device(self, device_id: str) -> DeviceRecord:
        device = await self._repo.get(device_id)
        device.revoked = True
        device.approved = False
        device.status = DeviceStatus.REVOKED
        self._secrets.revoke_device_credentials(device_id)
        return await self._repo.upsert(device)

    async def remove_device(self, device_id: str) -> None:
        self._secrets.revoke_device_credentials(device_id)
        await self._repo.delete(device_id)

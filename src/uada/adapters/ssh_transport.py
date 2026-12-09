"""Async SSH transport abstraction and AsyncSSH implementation."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Protocol

import asyncssh

from uada.core.exceptions import (
    AuthenticationError,
    DeviceOfflineError,
    ExecutionError,
)

SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9._:+@/-]+$")


def validate_safe_token(value: str, label: str = "identifier") -> str:
    """Ensure a parameter contains no shell metacharacters or whitespace."""
    if not value or not SAFE_IDENTIFIER_RE.match(value) or ".." in value:
        raise ExecutionError(f"Invalid {label}: {value!r}")
    return value


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str


class SSHTransport(Protocol):
    """Protocol for SSH command and file operations (mockable in tests)."""

    async def connect(
        self,
        host: str,
        port: int,
        username: str,
        password: str | None = None,
        client_keys: list[str] | None = None,
        timeout: int = 15,
    ) -> None: ...

    async def disconnect(self) -> None: ...

    async def run(self, command: str, timeout: int = 30) -> CommandResult: ...

    async def read_text(self, path: str) -> str: ...

    async def write_text(self, path: str, content: str) -> None: ...


class AsyncSSHTransport:
    """Production SSH transport backed by `asyncssh`."""

    def __init__(self) -> None:
        self._conn: asyncssh.SSHClientConnection | None = None

    async def connect(
        self,
        host: str,
        port: int,
        username: str,
        password: str | None = None,
        client_keys: list[str] | None = None,
        timeout: int = 15,
    ) -> None:
        try:
            self._conn = await asyncio.wait_for(
                asyncssh.connect(
                    host,
                    port=port,
                    username=username,
                    password=password,
                    client_keys=client_keys,
                    known_hosts=None,
                ),
                timeout=timeout,
            )
        except asyncssh.PermissionDenied as exc:
            raise AuthenticationError(f"SSH authentication failed for {username}@{host}: {exc}") from exc
        except (TimeoutError, OSError, asyncssh.Error) as exc:
            raise DeviceOfflineError(f"Unable to reach SSH target {host}:{port}: {exc}") from exc

    async def disconnect(self) -> None:
        if self._conn is not None:
            self._conn.close()
            await self._conn.wait_closed()
            self._conn = None

    async def run(self, command: str, timeout: int = 30) -> CommandResult:
        if self._conn is None:
            raise DeviceOfflineError("SSH transport is not connected.")
        try:
            res = await asyncio.wait_for(self._conn.run(command, check=False), timeout=timeout)
            return CommandResult(
                exit_code=res.exit_status if res.exit_status is not None else -1,
                stdout=res.stdout or "",
                stderr=res.stderr or "",
            )
        except TimeoutError as exc:
            raise ExecutionError(f"SSH command timed out after {timeout}s.") from exc
        except asyncssh.Error as exc:
            raise DeviceOfflineError(f"SSH connection lost during execution: {exc}") from exc

    async def read_text(self, path: str) -> str:
        if self._conn is None:
            raise DeviceOfflineError("SSH transport is not connected.")
        async with self._conn.start_sftp_client() as sftp, sftp.open(path, "r") as f:
            return await f.read()

    async def write_text(self, path: str, content: str) -> None:
        if self._conn is None:
            raise DeviceOfflineError("SSH transport is not connected.")
        async with self._conn.start_sftp_client() as sftp, sftp.open(path, "w") as f:
            await f.write(content)

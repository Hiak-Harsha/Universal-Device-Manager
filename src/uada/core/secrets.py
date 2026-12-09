"""Secure credential storage using OS-native keyring with safe fallback."""

from __future__ import annotations

import logging
from typing import Protocol

logger = logging.getLogger(__name__)

SERVICE_NAME = "uada-device-manager"


class SecretBackend(Protocol):
    def set_secret(self, key: str, value: str) -> None: ...
    def get_secret(self, key: str) -> str | None: ...
    def delete_secret(self, key: str) -> None: ...


class KeyringSecretBackend:
    """OS-native secret storage via `keyring`."""

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        import keyring

        self._keyring = keyring
        self._service_name = service_name

    def set_secret(self, key: str, value: str) -> None:
        self._keyring.set_password(self._service_name, key, value)

    def get_secret(self, key: str) -> str | None:
        return self._keyring.get_password(self._service_name, key)

    def delete_secret(self, key: str) -> None:
        try:
            self._keyring.delete_password(self._service_name, key)
        except Exception:
            pass


class InMemorySecretBackend:
    """Ephemeral secret store for isolated unit/integration tests."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    def set_secret(self, key: str, value: str) -> None:
        self._store[key] = value

    def get_secret(self, key: str) -> str | None:
        return self._store.get(key)

    def delete_secret(self, key: str) -> None:
        self._store.pop(key, None)


class SecretStore:
    """High-level secret manager that never logs or exposes raw secret values."""

    def __init__(self, backend: SecretBackend | None = None) -> None:
        if backend is not None:
            self._backend = backend
        else:
            try:
                self._backend = KeyringSecretBackend()
            except Exception as exc:
                logger.warning("Keyring unavailable (%s); using in-memory store.", exc)
                self._backend = InMemorySecretBackend()

    def store_device_credential(self, device_id: str, credential_name: str, secret: str) -> str:
        ref = f"device:{device_id}:{credential_name}"
        self._backend.set_secret(ref, secret)
        return ref

    def get_device_credential(self, device_id: str, credential_name: str) -> str | None:
        ref = f"device:{device_id}:{credential_name}"
        return self._backend.get_secret(ref)

    def revoke_device_credentials(self, device_id: str) -> None:
        for cred in ("ssh_password", "ssh_passphrase", "winrm_password", "api_token"):
            self._backend.delete_secret(f"device:{device_id}:{cred}")

    def set_secret(self, key: str, value: str) -> None:
        self._backend.set_secret(key, value)

    def get_secret(self, key: str) -> str | None:
        return self._backend.get_secret(key)

    def delete_secret(self, key: str) -> None:
        self._backend.delete_secret(key)

    def __repr__(self) -> str:
        return f"SecretStore(backend={type(self._backend).__name__})"

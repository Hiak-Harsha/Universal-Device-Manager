"""Custom exception hierarchy for UADA."""


class UADAError(Exception):
    """Base exception for all UADA errors."""


class DeviceNotFoundError(UADAError):
    """Raised when a target device ID or alias is not in the registry."""


class DeviceOfflineError(UADAError):
    """Raised when a target device is unreachable or offline."""


class DeviceRevokedError(UADAError):
    """Raised when attempting to operate on a revoked or disabled device."""


class AuthenticationError(UADAError):
    """Raised when device authentication fails."""


class UnsupportedCapabilityError(UADAError):
    """Raised when an adapter does not support a requested operation."""


class PolicyViolationError(UADAError):
    """Raised when an action violates security or operating-mode policy."""


class ApprovalRequiredError(UADAError):
    """Raised when an action requires explicit user approval before execution."""


class InsufficientPrivilegesError(UADAError):
    """Raised when the target session lacks required privileges."""


class ExecutionError(UADAError):
    """Raised when a validated action fails during execution."""


class VerificationError(UADAError):
    """Raised when post-execution verification fails."""


class BackupError(UADAError):
    """Raised when creating or validating a pre-change backup fails."""


class RollbackError(UADAError):
    """Raised when rolling back a failed or unwanted change fails."""

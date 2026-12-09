"""Core enumerations for UADA."""

from enum import StrEnum


class Platform(StrEnum):
    WINDOWS = "windows"
    LINUX = "linux"
    MACOS = "macos"
    ANDROID = "android"
    MOCK = "mock"


class ConnectionMethod(StrEnum):
    LOCAL = "local"
    SSH = "ssh"
    TAILSCALE_SSH = "tailscale_ssh"
    POWERSHELL_REMOTING = "powershell_remoting"
    ADB_USB = "adb_usb"
    ADB_WIRELESS = "adb_wireless"
    COMPANION_HTTPS = "companion_https"
    MOCK = "mock"


class DeviceStatus(StrEnum):
    PENDING = "pending"
    ONLINE = "online"
    OFFLINE = "offline"
    DISCONNECTED = "disconnected"
    ERROR = "error"
    DISABLED = "disabled"
    REVOKED = "revoked"


class OperatingMode(StrEnum):
    DIAGNOSTIC = "diagnostic"
    ASSISTED = "assisted"
    AUTONOMOUS = "autonomous"


class OperationType(StrEnum):
    DIAGNOSIS = "diagnosis"
    RECOMMENDATION = "recommendation"
    INSTALLATION = "installation"
    CONFIGURATION = "configuration"
    REPAIR = "repair"
    RECOVERY = "recovery"
    VERIFICATION = "verification"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ApprovalStatus(StrEnum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


class ActionStatus(StrEnum):
    PLANNED = "planned"
    AWAITING_APPROVAL = "awaiting_approval"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"
    BLOCKED = "blocked"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ConfidenceLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CONFIRMED = "confirmed"

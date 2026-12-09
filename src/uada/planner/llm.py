"""Provider-independent AI planner and validated execution orchestrator."""

from __future__ import annotations

import json
import re
import uuid
from typing import Protocol

from pydantic import BaseModel, Field

from uada.adapters.factory import AdapterFactory
from uada.core.enums import ActionStatus, ApprovalStatus, OperationType, RiskLevel
from uada.core.exceptions import (
    ApprovalRequiredError,
    DeviceNotFoundError,
    PolicyViolationError,
    VerificationError,
)
from uada.core.models import ActionResult, AuditRecord, DeviceRecord, PlannedAction
from uada.db.repository import AuditRepository, DeviceRepository
from uada.policy.engine import PolicyEngine


class ActionPlan(BaseModel):
    """Structured plan returned by an LLM or deterministic planner."""

    intent: str
    actions: list[PlannedAction] = Field(default_factory=list)
    explanation: str = ""


class LLMPlannerBackend(Protocol):
    """Provider-independent planner interface."""

    async def plan(self, user_request: str, devices: list[DeviceRecord]) -> ActionPlan: ...


class DeterministicRulePlanner:
    """Offline, deterministic natural-language intent parser for UADA."""

    async def plan(self, user_request: str, devices: list[DeviceRecord]) -> ActionPlan:
        text = user_request.strip()
        lower = text.lower()

        target_id = self._resolve_target(lower, devices)

        # Install pattern: "install <pkg> on <device>"
        m_install = re.search(r"install\s+([A-Za-z0-9._-]+)", lower)
        if m_install and target_id:
            pkg = m_install.group(1)
            return ActionPlan(
                intent="install_software",
                explanation=f"Planned installation of '{pkg}' on '{target_id}'.",
                actions=[
                    PlannedAction(
                        action="install_software",
                        target=target_id,
                        operation_type=OperationType.INSTALLATION,
                        parameters={"package": pkg},
                        risk_level=RiskLevel.MEDIUM,
                        approval_required=True,
                        reversible=True,
                        rationale=f"User requested installing {pkg}.",
                    )
                ],
            )

        # Update pattern
        if "update" in lower and target_id:
            return ActionPlan(
                intent="update_software",
                explanation=f"Planned software update on '{target_id}'.",
                actions=[
                    PlannedAction(
                        action="update_software",
                        target=target_id,
                        operation_type=OperationType.INSTALLATION,
                        parameters={},
                        risk_level=RiskLevel.MEDIUM,
                        approval_required=True,
                        reversible=False,
                        rationale="User requested software updates.",
                    )
                ],
            )

        # Diagnose / check pattern
        if any(k in lower for k in ("diagnose", "check", "health", "touchpad", "bluetooth", "disk", "network")) and target_id:
            cat = "general"
            for candidate in ("touchpad", "bluetooth", "wifi", "disk", "storage", "network", "drivers"):
                if candidate in lower:
                    cat = candidate
                    break
            return ActionPlan(
                intent="run_diagnostics",
                explanation=f"Planned read-only {cat} diagnostics on '{target_id}'.",
                actions=[
                    PlannedAction(
                        action="run_diagnostics",
                        target=target_id,
                        operation_type=OperationType.DIAGNOSIS,
                        parameters={"category": cat},
                        risk_level=RiskLevel.LOW,
                        approval_required=False,
                        reversible=True,
                        rationale=f"Non-destructive {cat} diagnostic inspection.",
                    )
                ],
            )

        return ActionPlan(
            intent="unknown",
            explanation="Could not map request to an allowlisted device action.",
            actions=[],
        )

    @staticmethod
    def _resolve_target(lower_text: str, devices: list[DeviceRecord]) -> str | None:
        for d in devices:
            if d.id.lower() in lower_text or d.name.lower() in lower_text:
                return d.id
        return devices[0].id if len(devices) == 1 else None


class OpenAICompatiblePlanner:
    """LLM-backed planner using OpenAI-compatible structured JSON outputs."""

    def __init__(self, model: str, api_key: str, base_url: str | None = None) -> None:
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self._model = model
        self._fallback = DeterministicRulePlanner()

    async def plan(self, user_request: str, devices: list[DeviceRecord]) -> ActionPlan:
        device_summary = [
            {"id": d.id, "name": d.name, "platform": d.platform.value, "status": d.status.value}
            for d in devices
        ]
        sys_prompt = (
            "You are the UADA AI Planner. Convert the user request into a JSON ActionPlan with keys: "
            "intent (string), explanation (string), actions (list of objects with action, target, "
            "operation_type, parameters, risk_level, approval_required, reversible, rationale). "
            "ONLY use allowlisted actions: install_software, uninstall_software, update_software, "
            "run_diagnostics, repair_driver, system_file_repair, restart_service, write_file, "
            "capture_screenshot, suspend_package, unsuspend_package. NEVER output shell commands."
        )
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {
                        "role": "user",
                        "content": json.dumps({"request": user_request, "devices": device_summary}),
                    },
                ],
                timeout=15.0,
            )
            raw = resp.choices[0].message.content or "{}"
            plan = ActionPlan.model_validate_json(raw)
            if not plan.actions:
                return await self._fallback.plan(user_request, devices)
            return plan
        except Exception:
            return await self._fallback.plan(user_request, devices)


def create_planner(settings: "UADASettings") -> LLMPlannerBackend:
    """Build the configured LLM planner (Ollama, OpenAI, or deterministic offline)."""
    provider = settings.llm_provider.lower()
    if provider == "ollama":
        return OpenAICompatiblePlanner(
            model=settings.llm_model or "llama3.2:latest",
            api_key="ollama",
            base_url=settings.llm_base_url or "http://127.0.0.1:11434/v1",
        )
    if provider == "openai":
        from uada.core.secrets import SecretStore

        api_key = SecretStore().get_secret(settings.llm_api_key_secret_name) or ""
        if api_key:
            return OpenAICompatiblePlanner(
                model=settings.llm_model,
                api_key=api_key,
                base_url=settings.llm_base_url,
            )
    return DeterministicRulePlanner()


class AIOrchestrator:
    """Coordinates planning -> policy validation -> approval -> execution -> verification -> audit."""

    def __init__(
        self,
        device_repo: DeviceRepository,
        audit_repo: AuditRepository,
        factory: AdapterFactory,
        policy: PolicyEngine,
        planner: LLMPlannerBackend | None = None,
    ) -> None:
        self._devices = device_repo
        self._audit = audit_repo
        self._factory = factory
        self._policy = policy
        self._planner = planner or DeterministicRulePlanner()

    async def plan_request(self, user_request: str) -> ActionPlan:
        devices = await self._devices.list_all(include_revoked=False)
        return await self._planner.plan(user_request, devices)

    async def execute_action(
        self,
        action: PlannedAction,
        *,
        approved: bool = False,
        user_request: str = "",
    ) -> ActionResult:
        device = await self._devices.get(action.target)
        self._policy.validate(
            action,
            device,
            capabilities=device.capabilities,
            approved=approved,
        )

        adapter = self._factory.create(device)
        await adapter.connect()
        try:
            res = await adapter.execute_validated_action(action)
            ver = await adapter.verify_operation(action, res)
            res.verification = ver
            if res.status == ActionStatus.SUCCEEDED and not ver.verified:
                res.status = ActionStatus.FAILED
                res.error = ver.notes or "Post-execution verification failed."
                raise VerificationError(res.error)

            await self._audit.record(
                AuditRecord(
                    task_id=res.task_id,
                    user_request=user_request or action.rationale or action.action,
                    target_device=device.id,
                    planned_action=action.model_dump(mode="json"),
                    actual_action=action.action,
                    approval_status=ApprovalStatus.APPROVED if approved else ApprovalStatus.NOT_REQUIRED,
                    result=res.status,
                    exit_status=res.exit_code,
                    verification_evidence=ver.model_dump(mode="json"),
                    error_information=res.error,
                    rollback_available=res.rollback_available,
                )
            )
            return res
        except (PolicyViolationError, ApprovalRequiredError, DeviceNotFoundError):
            raise
        except Exception as exc:
            task_id = f"task-{uuid.uuid4().hex[:8]}"
            await self._audit.record(
                AuditRecord(
                    task_id=task_id,
                    user_request=user_request or action.action,
                    target_device=device.id,
                    planned_action=action.model_dump(mode="json"),
                    actual_action=action.action,
                    approval_status=ApprovalStatus.APPROVED if approved else ApprovalStatus.NOT_REQUIRED,
                    result=ActionStatus.FAILED,
                    error_information=str(exc),
                )
            )
            raise
        finally:
            await adapter.disconnect()

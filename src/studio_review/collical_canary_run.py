"""Single separately authorized live canary across sidecar dispatch and evidence index.

Control plane only: no ComfyUI runtime imports. One admitted GPU canary requires an
explicit live authorization record and phase sign-off; pytest uses injected doubles.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from studio_review.collical_rehearse_dispatch import (
    DispatchBaseline,
    DrainInflight,
    RehearseOrchestrator,
    compare_dispatch_baseline,
)

CanaryDenyReason = Literal[
    "live_not_authorized",
    "phase_not_signed_off",
    "authorization_invalid",
    "canary_already_consumed",
    "canary_pending_recovery",
    "durable_state_unset",
    "integrity_failed",
    "reconciliation_failed",
    "canary_not_submitted",
]

CanaryStateStatus = Literal["pending_post", "submitted", "preflight_denied"]

_PREFLIGHT_DISPATCH_DENIALS = frozenset(
    {
        "submissions_frozen",
        "sidecar_not_authority",
        "baseline_drift",
        "cpu_gate_failed",
        "router_timeout",
        "router_unavailable",
        "router_denied",
        "evidence_missing",
        "evidence_unreliable",
    }
)

EvidenceLookup = Callable[[str], dict[str, Any]]
IntegrityProbe = Callable[[], dict[str, Any]]


@dataclass(frozen=True)
class LiveAuthorization:
    """Explicit owner authorization to submit exactly one live canary."""

    ticket: str
    phase: str
    authorized_by: str
    signed_off_at: str
    workflow_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket": self.ticket,
            "phase": self.phase,
            "authorized_by": self.authorized_by,
            "signed_off_at": self.signed_off_at,
            "workflow_id": self.workflow_id,
        }


@dataclass(frozen=True)
class PhaseSignOff:
    """Phase promotion sign-off paired with live authorization."""

    phase: str
    signed_off_by: str
    signed_off_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "signed_off_by": self.signed_off_by,
            "signed_off_at": self.signed_off_at,
        }


@dataclass(frozen=True)
class SourceRevisionPin:
    """Pinned workflow fingerprint and durable source revisions for reconciliation."""

    workflow_id: str
    payload_fingerprint: str
    source_revisions: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "payload_fingerprint": self.payload_fingerprint,
            "source_revisions": dict(self.source_revisions),
        }

    @classmethod
    def from_baseline(
        cls,
        baseline: DispatchBaseline,
        *,
        source_revisions: Mapping[str, str],
    ) -> SourceRevisionPin:
        return cls(
            workflow_id=baseline.workflow_id,
            payload_fingerprint=baseline.payload_fingerprint,
            source_revisions=dict(source_revisions),
        )


def _parse_utc_instant(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def load_canary_state(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("canary state must be a JSON object")
    return payload


def persist_canary_state(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(payload), sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def clear_canary_state(path: Path) -> None:
    if path.is_file():
        path.unlink()


def _authorization_identity_ok(auth: LiveAuthorization, sign_off: PhaseSignOff) -> list[str]:
    violations: list[str] = []
    if not auth.ticket.strip():
        violations.append("ticket")
    if not auth.phase.strip():
        violations.append("authorization_phase")
    if not auth.authorized_by.strip():
        violations.append("authorized_by")
    if not auth.signed_off_at.strip():
        violations.append("authorization_signed_off_at")
    if not sign_off.phase.strip():
        violations.append("sign_off_phase")
    if not sign_off.signed_off_by.strip():
        violations.append("signed_off_by")
    if not sign_off.signed_off_at.strip():
        violations.append("sign_off_signed_off_at")
    if auth.phase != sign_off.phase:
        violations.append("phase_mismatch")
    try:
        if _parse_utc_instant(sign_off.signed_off_at) < _parse_utc_instant(auth.signed_off_at):
            violations.append("sign_off_before_authorization")
    except ValueError:
        violations.append("timestamp_invalid")
    return violations


def _integrity_ok(report: Mapping[str, Any]) -> bool:
    if report.get("ok") is True:
        return True
    human = report.get("human_review") or {}
    plugins = report.get("plugin_trees") or {}
    return human.get("intact") is True and plugins.get("intact") is True


@dataclass
class CanaryOrchestrator:
    """One authorized canary with evidence reconciliation and legacy rollback."""

    baseline: DispatchBaseline
    revision_pin: SourceRevisionPin
    dispatch: RehearseOrchestrator
    evidence_lookup: EvidenceLookup
    integrity_probe: IntegrityProbe
    state_path: Path | None = None
    live_authorization: LiveAuthorization | None = None
    phase_sign_off: PhaseSignOff | None = None
    canary_submitted: bool = False
    canary_pending_recovery: bool = False
    canary_client_id: str | None = None
    canary_prompt_id: str | None = None
    canary_ack: dict[str, Any] | None = None
    evidence_log: list[dict[str, Any]] = field(default_factory=list)

    def _record(self, event: str, **fields: Any) -> None:
        self.evidence_log.append({"event": event, **fields})

    def record_live_authorization(self, authorization: LiveAuthorization) -> dict[str, Any]:
        if authorization.workflow_id != self.baseline.workflow_id:
            raise ValueError("authorization workflow_id does not match pinned baseline")
        self.live_authorization = authorization
        self._record("live_authorization_recorded", **authorization.to_dict())
        return {"state": "recorded", "authorization": authorization.to_dict()}

    def record_phase_sign_off(self, sign_off: PhaseSignOff) -> dict[str, Any]:
        if not self.live_authorization:
            raise ValueError("live authorization required before phase sign-off")
        if sign_off.phase != self.live_authorization.phase:
            raise ValueError("phase sign-off does not match live authorization phase")
        self.phase_sign_off = sign_off
        self._record("phase_sign_off_recorded", **sign_off.to_dict())
        return {"state": "recorded", "sign_off": sign_off.to_dict()}

    def _authorization_ready(self) -> bool:
        return self.live_authorization is not None and self.phase_sign_off is not None

    def hydrate_from_durable_state(self) -> dict[str, Any] | None:
        """Load persisted canary consumption so restarts cannot silently retry."""
        if self.state_path is None:
            return None
        loaded = load_canary_state(self.state_path)
        if loaded is None:
            return None
        status = loaded.get("status")
        client_id = loaded.get("client_id")
        if not isinstance(status, str) or not isinstance(client_id, str):
            raise ValueError("canary state missing status or client_id")
        self.canary_client_id = client_id
        prompt_id = loaded.get("prompt_id")
        if isinstance(prompt_id, str) and prompt_id.strip():
            self.canary_prompt_id = prompt_id
        if status == "submitted":
            self.canary_submitted = True
            self.canary_pending_recovery = False
        elif status == "pending_post":
            self.canary_submitted = True
            self.canary_pending_recovery = True
            self.dispatch.freeze("canary_pending_recovery")
        elif status == "preflight_denied":
            if self.state_path is not None:
                clear_canary_state(self.state_path)
            self._record("canary_state_hydrated_preflight_denied", **loaded)
            return loaded
        else:
            raise ValueError(f"unsupported canary state status: {status}")
        self._record("canary_state_hydrated", **loaded)
        return loaded

    def operator_recover_pending_canary(self) -> dict[str, Any]:
        """Explicit operator recovery after reconciling an ambiguous pending_post."""
        if not self.canary_pending_recovery:
            return {"state": "noop", "reason": "no_pending_recovery"}
        if self.state_path is not None:
            clear_canary_state(self.state_path)
        self.canary_submitted = False
        self.canary_pending_recovery = False
        self.canary_client_id = None
        self.canary_prompt_id = None
        self.canary_ack = None
        if self.dispatch.frozen:
            self.dispatch.frozen = False
        self._record("canary_operator_recovery")
        return {"state": "recovered"}

    def _persist_canary_consumption(
        self,
        *,
        client_id: str,
        status: CanaryStateStatus,
        dispatch_denied_reason: str | None = None,
    ) -> None:
        if self.state_path is None or not self.live_authorization or not self.phase_sign_off:
            return
        payload: dict[str, Any] = {
            "status": status,
            "client_id": client_id,
            "workflow_id": self.live_authorization.workflow_id,
            "ticket": self.live_authorization.ticket,
            "phase": self.live_authorization.phase,
            "authorized_by": self.live_authorization.authorized_by,
            "signed_off_by": self.phase_sign_off.signed_off_by,
            "consumed_at": datetime.now(UTC).isoformat(),
            "prompt_id": self.canary_prompt_id,
        }
        if dispatch_denied_reason:
            payload["dispatch_denied_reason"] = dispatch_denied_reason
        persist_canary_state(self.state_path, payload)

    def verify_domain_integrity(self) -> dict[str, Any]:
        report = self.integrity_probe()
        ok = _integrity_ok(report)
        self._record("integrity_check", ok=ok, report=report)
        return {"ok": ok, **report}

    def attempt_canary_dispatch(
        self,
        *,
        api_prompt: Mapping[str, Any],
        workflow: Mapping[str, Any] | None,
        client_id: str,
    ) -> dict[str, Any]:
        if not self.live_authorization:
            self._record("deny", reason="live_not_authorized")
            return {"state": "denied", "reason": "live_not_authorized", "submissions": 0}
        if not self.phase_sign_off:
            self._record("deny", reason="phase_not_signed_off")
            return {"state": "denied", "reason": "phase_not_signed_off", "submissions": 0}
        violations = _authorization_identity_ok(self.live_authorization, self.phase_sign_off)
        if violations:
            self._record("deny", reason="authorization_invalid", violations=violations)
            return {
                "state": "denied",
                "reason": "authorization_invalid",
                "submissions": 0,
                "violations": violations,
            }
        if self.canary_pending_recovery:
            self._record("deny", reason="canary_pending_recovery")
            return {
                "state": "denied",
                "reason": "canary_pending_recovery",
                "submissions": len(self.dispatch.submissions),
            }
        if self.canary_submitted:
            self._record("deny", reason="canary_already_consumed")
            return {
                "state": "denied",
                "reason": "canary_already_consumed",
                "submissions": len(self.dispatch.submissions),
            }
        if self.state_path is None:
            self._record("deny", reason="durable_state_unset")
            return {
                "state": "denied",
                "reason": "durable_state_unset",
                "submissions": 0,
            }

        auth_workflow = self.live_authorization.workflow_id
        if (
            auth_workflow != self.baseline.workflow_id
            or auth_workflow != self.revision_pin.workflow_id
        ):
            self.dispatch.freeze("baseline_drift")
            self._record(
                "deny",
                reason="baseline_drift",
                workflow_id={
                    "authorization": auth_workflow,
                    "baseline": self.baseline.workflow_id,
                    "revision_pin": self.revision_pin.workflow_id,
                },
            )
            return {
                "state": "denied",
                "reason": "baseline_drift",
                "submissions": 0,
            }

        integrity = self.verify_domain_integrity()
        if not integrity["ok"]:
            self.dispatch.freeze("integrity_failed")
            self._record("deny", reason="integrity_failed", integrity=integrity)
            return {
                "state": "denied",
                "reason": "integrity_failed",
                "submissions": 0,
                "integrity": integrity,
            }

        parity = compare_dispatch_baseline(
            api_prompt=api_prompt,
            workflow=workflow,
            baseline=self.baseline,
        )
        if not parity["ok"]:
            self.dispatch.freeze("baseline_drift")
            self._record("deny", reason="baseline_drift", parity=parity)
            return {
                "state": "denied",
                "reason": "baseline_drift",
                "submissions": 0,
                "parity": parity,
            }

        self.dispatch.rehearse_mode = False
        if self.dispatch.authority != "sidecar":
            self.dispatch.activate_sidecar_authority()

        self._persist_canary_consumption(client_id=client_id, status="pending_post")
        self.canary_submitted = True
        self.canary_client_id = client_id

        result = self.dispatch.attempt_dispatch(
            workflow_id=self.baseline.workflow_id,
            api_prompt=api_prompt,
            workflow=workflow,
            client_id=client_id,
        )
        if result.get("state") != "submitted":
            denied_reason = result.get("reason")
            if isinstance(denied_reason, str) and denied_reason in _PREFLIGHT_DISPATCH_DENIALS:
                self.canary_submitted = False
                self.canary_client_id = None
                self._persist_canary_consumption(
                    client_id=client_id,
                    status="preflight_denied",
                    dispatch_denied_reason=denied_reason,
                )
                self._record("deny", reason="preflight_denied", dispatch=result)
                return result
            self.canary_pending_recovery = True
            self.dispatch.freeze("canary_pending_recovery")
            self._persist_canary_consumption(client_id=client_id, status="pending_post")
            return result

        ack = result.get("ack") or {}
        resolved = self.dispatch.reconcile_ambiguous_ack(ack, client_id=client_id)
        prompt_id = resolved.get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id.strip():
            self.dispatch.freeze("reconciliation_failed")
            self.canary_pending_recovery = True
            self._persist_canary_consumption(client_id=client_id, status="pending_post")
            self._record("deny", reason="reconciliation_failed", ack=ack, resolved=resolved)
            return {
                "state": "denied",
                "reason": "reconciliation_failed",
                "submissions": len(self.dispatch.submissions),
                "resolved": resolved,
            }

        self.canary_prompt_id = prompt_id
        self.canary_ack = dict(ack)
        self.canary_pending_recovery = False
        self._persist_canary_consumption(client_id=client_id, status="submitted")
        self._record(
            "canary_submitted",
            client_id=client_id,
            prompt_id=prompt_id,
            authorization=self.live_authorization.to_dict(),
            sign_off=self.phase_sign_off.to_dict(),
        )
        return {
            "state": "submitted",
            "reason": "canary_admitted",
            "submissions": 1,
            "prompt_id": prompt_id,
            "client_id": client_id,
            "ack": ack,
        }

    def reconcile_canary_evidence(self) -> dict[str, Any]:
        if not self.canary_submitted or not self.canary_prompt_id:
            self._record("deny", reason="canary_not_submitted")
            return {"state": "denied", "reason": "canary_not_submitted"}

        indexed = self.evidence_lookup(self.canary_prompt_id)
        run_id = indexed.get("run_id")
        revisions = indexed.get("source_revisions") or {}
        mismatches: list[str] = []
        if not isinstance(run_id, str) or not run_id.strip():
            mismatches.append("run_id_missing")
        expected_run = indexed.get("expected_run_id")
        if isinstance(expected_run, str) and expected_run and run_id != expected_run:
            mismatches.append("run_id")
        if indexed.get("workflow_id") != self.revision_pin.workflow_id:
            mismatches.append("workflow_id")
        if indexed.get("payload_fingerprint") != self.revision_pin.payload_fingerprint:
            mismatches.append("payload_fingerprint")
        for key, expected_sha in self.revision_pin.source_revisions.items():
            actual = revisions.get(key) if isinstance(revisions, Mapping) else None
            if actual != expected_sha:
                mismatches.append(f"revision:{key}")

        parity = {
            "ok": not mismatches,
            "prompt_id": self.canary_prompt_id,
            "client_id": self.canary_client_id,
            "run_id": run_id,
            "mismatches": mismatches,
            "indexed": indexed,
            "pin": self.revision_pin.to_dict(),
        }
        self._record("canary_reconciled", **parity)
        return {"state": "reconciled" if parity["ok"] else "mismatch", **parity}

    def complete_canary_verification(self) -> dict[str, Any]:
        """Post-canary integrity and evidence reconciliation; rollback on failure."""
        integrity = self.verify_domain_integrity()
        evidence = self.reconcile_canary_evidence()
        ok = integrity["ok"] and evidence.get("state") == "reconciled" and evidence.get("ok")
        if ok:
            self._record("canary_complete", integrity=integrity, evidence=evidence)
            return {
                "state": "complete",
                "integrity": integrity,
                "evidence": evidence,
                "submissions": len(self.dispatch.submissions),
            }

        reason = "integrity_failed" if not integrity["ok"] else "reconciliation_failed"
        self.dispatch.freeze(reason)
        drained = self.dispatch.drain_inflight()
        rollback = self.dispatch.rollback_to_legacy()
        self._record(
            "canary_failed_rollback",
            reason=reason,
            integrity=integrity,
            evidence=evidence,
            rollback=rollback,
            drained=drained,
        )
        return {
            "state": "rolled_back",
            "reason": reason,
            "integrity": integrity,
            "evidence": evidence,
            "rollback": rollback,
            "drained": drained,
        }

    def phase_report(self) -> dict[str, Any]:
        return {
            "authorization": (
                self.live_authorization.to_dict() if self.live_authorization else None
            ),
            "sign_off": self.phase_sign_off.to_dict() if self.phase_sign_off else None,
            "canary_submitted": self.canary_submitted,
            "canary_prompt_id": self.canary_prompt_id,
            "dispatch": self.dispatch.phase_report(),
            "evidence": list(self.evidence_log),
        }


def build_canary_orchestrator(
    *,
    baseline: DispatchBaseline,
    source_revisions: Mapping[str, str],
    router_probe: Callable[[], dict[str, Any]],
    cpu_gate: Callable[[dict[str, Any]], dict[str, Any]],
    evidence_gate: Callable[[], dict[str, Any]],
    post_prompt: Callable[[dict[str, Any]], dict[str, Any]],
    queue_snapshot: Callable[[], dict[str, Any]],
    history_snapshot: Callable[[], dict[str, Any]],
    drain_inflight: DrainInflight,
    evidence_lookup: EvidenceLookup,
    integrity_probe: IntegrityProbe,
    state_path: Path | None = None,
) -> CanaryOrchestrator:
    """Factory wiring dispatch gates with canary-specific reconciliation ports."""
    dispatch = RehearseOrchestrator(
        baseline=baseline,
        router_probe=router_probe,
        cpu_gate=cpu_gate,
        evidence_gate=evidence_gate,
        post_prompt=post_prompt,
        queue_snapshot=queue_snapshot,
        history_snapshot=history_snapshot,
        drain_inflight=drain_inflight,
        authority="sidecar",
        rehearse_mode=False,
        sidecar_idle=False,
    )
    pin = SourceRevisionPin.from_baseline(baseline, source_revisions=source_revisions)
    orch = CanaryOrchestrator(
        baseline=baseline,
        revision_pin=pin,
        dispatch=dispatch,
        evidence_lookup=evidence_lookup,
        integrity_probe=integrity_probe,
        state_path=state_path,
    )
    orch.hydrate_from_durable_state()
    return orch
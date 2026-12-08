"""Loopback rehearse orchestration for Comfy dispatch cutover and rollback.

Control plane only: no ComfyUI runtime imports. Injection ports stand in for Router,
CPU gates, Library evidence, and the existing Comfy HTTP API during rehearsal.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

Authority = Literal["legacy", "sidecar"]
DenyReason = Literal[
    "submissions_frozen",
    "sidecar_not_authority",
    "baseline_drift",
    "cpu_gate_failed",
    "router_denied",
    "router_unavailable",
    "router_timeout",
    "evidence_missing",
    "evidence_unreliable",
    "rehearse_mode",
    "post_prompt_ambiguous",
]

PINNED_KREA_BUS_CONTRACT: dict[str, Any] = {
    "max_linear_nodes": 7,
    "max_lora_slots": 3,
    "lora_slot_roles": ["identity_character", "act_or_pose", "optical_or_finish"],
    "infer_sampler": "euler",
    "infer_scheduler": "simple",
    "infer_steps": 8,
    "infer_cfg": 1.0,
}

PostPrompt = Callable[[dict[str, Any]], dict[str, Any]]
QueueSnapshot = Callable[[], dict[str, Any]]
HistorySnapshot = Callable[[], dict[str, Any]]
RouterProbe = Callable[[], dict[str, Any]]
CpuGate = Callable[[dict[str, Any]], dict[str, Any]]
EvidenceGate = Callable[[], dict[str, Any]]
DrainInflight = Callable[[], dict[str, Any]]


@dataclass(frozen=True)
class DispatchBaseline:
    """Pinned normalized payload fingerprint and KREA_BUS spine for one workflow."""

    workflow_id: str
    payload_fingerprint: str
    krea_bus_spine: tuple[str, ...]
    krea_bus_contract: dict[str, Any] = field(default_factory=lambda: dict(PINNED_KREA_BUS_CONTRACT))

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "payload_fingerprint": self.payload_fingerprint,
            "krea_bus_spine": list(self.krea_bus_spine),
            "krea_bus_contract": self.krea_bus_contract,
        }

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> DispatchBaseline:
        spine = payload.get("krea_bus_spine")
        if not isinstance(spine, list) or not spine:
            raise ValueError("baseline missing krea_bus_spine")
        contract = payload.get("krea_bus_contract")
        if not isinstance(contract, dict):
            contract = dict(PINNED_KREA_BUS_CONTRACT)
        return cls(
            workflow_id=str(payload.get("workflow_id") or ""),
            payload_fingerprint=str(payload.get("payload_fingerprint") or ""),
            krea_bus_spine=tuple(str(item) for item in spine),
            krea_bus_contract=dict(contract),
        )


def normalize_api_prompt(api_prompt: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-copy an API prompt and enforce single-backslash LoRA paths."""
    if not isinstance(api_prompt, Mapping) or not api_prompt:
        raise ValueError("api_prompt must be a non-empty JSON object.")
    cleaned: dict[str, Any] = copy.deepcopy(dict(api_prompt))
    for node_id, node in cleaned.items():
        if not isinstance(node, dict) or not node.get("class_type"):
            raise ValueError(f"Node {node_id!r} must be an object with 'class_type'.")
        inputs = node.get("inputs")
        if isinstance(inputs, dict):
            lora_val = inputs.get("lora_name")
            if isinstance(lora_val, str) and lora_val.strip():
                inputs["lora_name"] = lora_val.strip().replace("/", "\\")
    return cleaned


def payload_fingerprint(api_prompt: Mapping[str, Any]) -> str:
    normalized = normalize_api_prompt(api_prompt)
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def extract_krea_bus_spine(workflow: Mapping[str, Any]) -> list[str]:
    """Walk KREA_BUS links on a flat workflow canvas and return ordered node types."""
    nodes = workflow.get("nodes")
    links = workflow.get("links")
    if not isinstance(nodes, list) or not isinstance(links, list):
        raise ValueError("workflow must include nodes and links lists")
    by_id = {int(node["id"]): node for node in nodes if isinstance(node, dict) and "id" in node}
    incoming: dict[int, int] = {}
    for raw in links:
        if not isinstance(raw, list) or len(raw) < 6 or raw[5] != "KREA_BUS":
            continue
        _lid, fr, _fs, to, _ts, _typ = raw[:6]
        incoming[int(to)] = int(fr)
    if not incoming:
        raise ValueError("no KREA_BUS links found")
    touched = set(incoming) | set(incoming.values())
    heads = [node_id for node_id in touched if node_id not in incoming]
    if len(heads) != 1:
        raise ValueError(f"expected one KREA_BUS spine head, found {len(heads)}")
    children = {parent: child for child, parent in incoming.items()}
    ordered: list[str] = []
    cur: int | None = heads[0]
    while cur is not None:
        node = by_id.get(cur)
        if node is None:
            raise ValueError(f"missing node id {cur}")
        ordered.append(str(node.get("type") or ""))
        cur = children.get(cur)
    return ordered


def compare_dispatch_baseline(
    *,
    api_prompt: Mapping[str, Any],
    workflow: Mapping[str, Any] | None,
    baseline: DispatchBaseline,
) -> dict[str, Any]:
    """Compare normalized payload and seven-node spine against the pinned baseline."""
    fingerprint = payload_fingerprint(api_prompt)
    if workflow is not None:
        spine = extract_krea_bus_spine(workflow)
    else:
        spine = list(baseline.krea_bus_spine)
    contract = baseline.krea_bus_contract
    mismatches: list[str] = []
    if fingerprint != baseline.payload_fingerprint:
        mismatches.append("payload_fingerprint")
    if tuple(spine) != baseline.krea_bus_spine:
        mismatches.append("krea_bus_spine")
    if len(spine) != int(contract.get("max_linear_nodes", 7)):
        mismatches.append("spine_length")
    lora_roles = contract.get("lora_slot_roles") or []
    if len(lora_roles) != int(contract.get("max_lora_slots", 3)):
        mismatches.append("lora_slot_roles")
    return {
        "ok": not mismatches,
        "payload_fingerprint": fingerprint,
        "krea_bus_spine": spine,
        "mismatches": mismatches,
        "baseline": baseline.to_dict(),
    }


@dataclass
class RehearseOrchestrator:
    """Single dispatch authority rehearsal with freeze and legacy rollback."""

    baseline: DispatchBaseline
    router_probe: RouterProbe
    cpu_gate: CpuGate
    evidence_gate: EvidenceGate
    post_prompt: PostPrompt
    queue_snapshot: QueueSnapshot
    history_snapshot: HistorySnapshot
    drain_inflight: DrainInflight
    authority: Authority = "legacy"
    rehearse_mode: bool = True
    sidecar_idle: bool = True
    frozen: bool = False
    submissions: list[dict[str, Any]] = field(default_factory=list)
    evidence_log: list[dict[str, Any]] = field(default_factory=list)

    def _record(self, event: str, **fields: Any) -> None:
        entry = {"event": event, **fields}
        self.evidence_log.append(entry)

    def activate_sidecar_authority(self) -> None:
        self.authority = "sidecar"
        self.sidecar_idle = False
        self._record("sidecar_authority_active")

    def attempt_dispatch(
        self,
        *,
        workflow_id: str,
        api_prompt: Mapping[str, Any],
        workflow: Mapping[str, Any] | None,
        client_id: str,
    ) -> dict[str, Any]:
        if self.frozen:
            self._record("deny", reason="submissions_frozen")
            return {"state": "denied", "reason": "submissions_frozen", "submissions": 0}
        if self.authority != "sidecar":
            self._record("deny", reason="sidecar_not_authority", authority=self.authority)
            return {
                "state": "denied",
                "reason": "sidecar_not_authority",
                "submissions": 0,
            }
        parity = compare_dispatch_baseline(
            api_prompt=api_prompt,
            workflow=workflow,
            baseline=self.baseline,
        )
        if workflow_id and workflow_id != self.baseline.workflow_id:
            parity = {**parity, "ok": False, "mismatches": [*parity["mismatches"], "workflow_id"]}
        if not parity["ok"]:
            self.freeze("baseline_drift")
            self._record("deny", reason="baseline_drift", parity=parity)
            return {"state": "denied", "reason": "baseline_drift", "submissions": 0, "parity": parity}

        cpu = self.cpu_gate(dict(api_prompt))
        if not cpu.get("ok"):
            self._record("deny", reason="cpu_gate_failed", cpu=cpu)
            return {"state": "denied", "reason": "cpu_gate_failed", "submissions": 0, "cpu": cpu}

        try:
            router = self.router_probe()
        except TimeoutError:
            self._record("deny", reason="router_timeout")
            return {"state": "denied", "reason": "router_timeout", "submissions": 0}
        except OSError:
            self._record("deny", reason="router_unavailable")
            return {"state": "denied", "reason": "router_unavailable", "submissions": 0}
        if not router.get("allowed"):
            self._record("deny", reason="router_denied", router=router)
            return {"state": "denied", "reason": "router_denied", "submissions": 0, "router": router}
        if router.get("reachable") is False and router.get("allowed") is not True:
            self._record("deny", reason="router_unavailable", router=router)
            return {
                "state": "denied",
                "reason": "router_unavailable",
                "submissions": 0,
                "router": router,
            }

        evidence = self.evidence_gate()
        if evidence.get("state") == "hold":
            reason = str(evidence.get("reason") or "evidence_missing")
            mapped: DenyReason = (
                "evidence_unreliable" if reason == "evidence_unreliable" else "evidence_missing"
            )
            self._record("deny", reason=mapped, evidence=evidence)
            return {"state": "denied", "reason": mapped, "submissions": 0, "evidence": evidence}

        if self.rehearse_mode:
            self._record("rehearse_admitted", client_id=client_id, router=router, cpu=cpu)
            return {"state": "rehearse_admitted", "reason": "rehearse_mode", "submissions": 0}

        body = {
            "prompt": normalize_api_prompt(api_prompt),
            "client_id": client_id,
        }
        try:
            ack = self.post_prompt(body)
        except Exception as exc:
            self.freeze("post_prompt_ambiguous")
            resolved = self.reconcile_ambiguous_ack({}, client_id=client_id)
            self._record(
                "post_prompt_failed",
                client_id=client_id,
                error=repr(exc),
                resolved=resolved,
            )
            if resolved.get("state") == "resolved":
                prompt_id = resolved.get("prompt_id")
                ack = {"prompt_id": prompt_id}
                record = {"client_id": client_id, "ack": ack, "source": resolved.get("source")}
                self.submissions.append(record)
                self._record("submitted_after_reconcile", **record)
                return {
                    "state": "submitted",
                    "submissions": len(self.submissions),
                    "ack": ack,
                    "reconciled": True,
                }
            self._record("deny", reason="post_prompt_ambiguous", resolved=resolved)
            return {
                "state": "denied",
                "reason": "post_prompt_ambiguous",
                "submissions": len(self.submissions),
                "resolved": resolved,
            }

        record = {"client_id": client_id, "ack": ack}
        self.submissions.append(record)
        self._record("submitted", **record)
        return {"state": "submitted", "submissions": len(self.submissions), "ack": ack}

    def reconcile_ambiguous_ack(self, ack: Mapping[str, Any], *, client_id: str) -> dict[str, Any]:
        """Match an ambiguous acknowledgement against queue and history before retry."""
        prompt_id = ack.get("prompt_id")
        if isinstance(prompt_id, str) and prompt_id.strip():
            return {"state": "resolved", "prompt_id": prompt_id, "source": "ack"}

        queue = self.queue_snapshot()
        pending = queue.get("queue_pending") or []
        running = queue.get("queue_running") or []
        for item in (*pending, *running):
            if not isinstance(item, dict):
                continue
            if str(item.get("client_id") or "") == client_id:
                resolved = str(item.get("prompt_id") or "")
                if resolved:
                    self._record(
                        "reconciled_queue",
                        client_id=client_id,
                        prompt_id=resolved,
                    )
                    return {"state": "resolved", "prompt_id": resolved, "source": "queue"}

        history = self.history_snapshot()
        by_client = history.get("by_client_id") or {}
        resolved = by_client.get(client_id)
        if isinstance(resolved, str) and resolved:
            self._record(
                "reconciled_history",
                client_id=client_id,
                prompt_id=resolved,
            )
            return {"state": "resolved", "prompt_id": resolved, "source": "history"}

        self._record("reconcile_unknown", client_id=client_id, ack=dict(ack))
        return {"state": "unknown", "client_id": client_id}

    def freeze(self, reason: str) -> None:
        self.frozen = True
        self._record("freeze", reason=reason)

    def rollback_to_legacy(self) -> dict[str, Any]:
        """Drain sidecar work, restore legacy authority, and leave sidecar idle."""
        if not self.frozen:
            self.freeze("rollback")
        drained = self.drain_inflight()
        previous_authority = self.authority
        self.authority = "legacy"
        self.sidecar_idle = True
        self.frozen = False
        report = {
            "previous_authority": previous_authority,
            "active_route": "legacy",
            "sidecar_idle": self.sidecar_idle,
            "legacy_active": self.authority == "legacy",
            "drained": drained,
            "evidence_retained": len(self.evidence_log),
            "submission_count": len(self.submissions),
        }
        self._record("rollback_complete", **report)
        return report

    def phase_report(self) -> dict[str, Any]:
        return {
            "authority": self.authority,
            "sidecar_idle": self.sidecar_idle,
            "frozen": self.frozen,
            "submission_count": len(self.submissions),
            "evidence": list(self.evidence_log),
        }
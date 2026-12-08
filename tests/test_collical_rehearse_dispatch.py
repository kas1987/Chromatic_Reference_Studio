"""Rehearse sidecar dispatch gates, reconciliation, and legacy rollback (#20)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from studio_review import collical_rehearse_dispatch as rehearse
from tests.collical_rehearse_fixtures import MINI_API_PROMPT, MINI_WORKFLOW, make_baseline

REPO_ROOT = Path(__file__).resolve().parents[1]
SIDECAR = REPO_ROOT / "src" / "studio_review" / "collical_rehearse_dispatch.py"
_BANNED_ROOTS = frozenset({"comfy", "comfy_api", "folder_paths", "nodes"})


def _orchestrator(**overrides):
    submissions: list[dict] = []

    def post_prompt(body: dict) -> dict:
        submissions.append(body)
        return {"prompt_id": f"pid-{len(submissions)}", "number": len(submissions)}

    defaults = {
        "baseline": make_baseline(),
        "router_probe": lambda: {"allowed": True, "reachable": True, "holder": "idle"},
        "cpu_gate": lambda _payload: {"ok": True},
        "evidence_gate": lambda: {"state": "ready"},
        "post_prompt": post_prompt,
        "queue_snapshot": lambda: {"queue_pending": [], "queue_running": []},
        "history_snapshot": lambda: {"by_client_id": {}},
        "drain_inflight": lambda: {"drained": 0},
        "rehearse_mode": True,
    }
    defaults.update(overrides)
    orch = rehearse.RehearseOrchestrator(**defaults)
    orch._test_submissions = submissions  # type: ignore[attr-defined]
    return orch


def test_no_comfyui_runtime_imports_in_sidecar():
    tree = ast.parse(SIDECAR.read_text(encoding="utf-8"), filename=str(SIDECAR))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                assert root not in _BANNED_ROOTS
        if isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".", 1)[0]
            assert root not in _BANNED_ROOTS


def test_baseline_parity_matches_pinned_spine_and_payload():
    baseline = make_baseline()
    report = rehearse.compare_dispatch_baseline(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        baseline=baseline,
    )
    assert report["ok"] is True
    assert report["krea_bus_spine"] == list(baseline.krea_bus_spine)
    assert len(report["krea_bus_spine"]) == rehearse.PINNED_KREA_BUS_CONTRACT["max_linear_nodes"]


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("cpu", "cpu_gate_failed"),
        ("router", "router_denied"),
        ("router_unreachable", "router_unavailable"),
        ("router_timeout", "router_timeout"),
        ("evidence", "evidence_missing"),
        ("evidence_unreliable", "evidence_unreliable"),
    ],
)
def test_denied_paths_submit_zero_jobs(field, reason):
    orch = _orchestrator()
    orch.activate_sidecar_authority()

    if field == "cpu":
        orch.cpu_gate = lambda _p: {"ok": False, "reason": "sharpness_below_floor"}
    elif field == "router":
        orch.router_probe = lambda: {"allowed": False, "reachable": True, "holder": "lmstudio"}
    elif field == "router_unreachable":
        orch.router_probe = lambda: (_ for _ in ()).throw(OSError("connection refused"))
    elif field == "router_timeout":
        orch.router_probe = lambda: (_ for _ in ()).throw(TimeoutError("timed out"))
    elif field == "evidence":
        orch.evidence_gate = lambda: {"state": "hold", "reason": "evidence_unavailable"}
    elif field == "evidence_unreliable":
        orch.evidence_gate = lambda: {"state": "hold", "reason": "evidence_unreliable"}

    result = orch.attempt_dispatch(
        workflow_id="rehearse-mini-reflib",
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id=f"client-{reason}",
    )
    assert result["state"] == "denied"
    assert result["reason"] == reason
    assert result["submissions"] == 0
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]


def test_rehearse_admits_without_live_submission():
    orch = _orchestrator(rehearse_mode=True)
    orch.activate_sidecar_authority()
    result = orch.attempt_dispatch(
        workflow_id="rehearse-mini-reflib",
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="client-ok",
    )
    assert result["state"] == "rehearse_admitted"
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]


def test_ambiguous_ack_reconciles_against_queue_before_retry():
    orch = _orchestrator(
        queue_snapshot=lambda: {
            "queue_pending": [{"client_id": "cid-1", "prompt_id": "queued-9"}],
            "queue_running": [],
        },
        history_snapshot=lambda: {"by_client_id": {}},
    )
    resolved = orch.reconcile_ambiguous_ack({}, client_id="cid-1")
    assert resolved == {"state": "resolved", "prompt_id": "queued-9", "source": "queue"}


def test_ambiguous_ack_reconciles_against_history_before_retry():
    orch = _orchestrator(
        queue_snapshot=lambda: {"queue_pending": [], "queue_running": []},
        history_snapshot=lambda: {"by_client_id": {"cid-2": "hist-3"}},
    )
    resolved = orch.reconcile_ambiguous_ack({"number": 1}, client_id="cid-2")
    assert resolved == {"state": "resolved", "prompt_id": "hist-3", "source": "history"}


def test_post_prompt_failure_freezes_and_reconciles_by_client_id():
    calls = {"posts": 0}

    def exploding_post(_body: dict) -> dict:
        calls["posts"] += 1
        raise TimeoutError("comfy post hung")

    orch = _orchestrator(
        rehearse_mode=False,
        post_prompt=exploding_post,
        queue_snapshot=lambda: {
            "queue_pending": [{"client_id": "cid-timeout", "prompt_id": "queued-after-timeout"}],
            "queue_running": [],
        },
    )
    orch.activate_sidecar_authority()
    result = orch.attempt_dispatch(
        workflow_id="rehearse-mini-reflib",
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="cid-timeout",
    )
    assert calls["posts"] == 1
    assert result["state"] == "submitted"
    assert result["ack"]["prompt_id"] == "queued-after-timeout"
    assert result["submissions"] == 1
    assert orch.frozen is True
    replay = orch.attempt_dispatch(
        workflow_id="rehearse-mini-reflib",
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="cid-timeout-2",
    )
    assert replay["state"] == "denied"
    assert replay["reason"] == "submissions_frozen"


def test_post_prompt_failure_without_reconcile_denies_ambiguous():
    orch = _orchestrator(
        rehearse_mode=False,
        post_prompt=lambda _body: (_ for _ in ()).throw(OSError("reset")),
        queue_snapshot=lambda: {"queue_pending": [], "queue_running": []},
        history_snapshot=lambda: {"by_client_id": {}},
    )
    orch.activate_sidecar_authority()
    result = orch.attempt_dispatch(
        workflow_id="rehearse-mini-reflib",
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="cid-miss",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "post_prompt_ambiguous"
    assert result["submissions"] == 0
    assert orch.frozen is True


def test_freeze_and_rollback_restores_legacy_route_and_idle_sidecar():
    orch = _orchestrator(rehearse_mode=False)
    orch.activate_sidecar_authority()
    orch.attempt_dispatch(
        workflow_id="rehearse-mini-reflib",
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="live-1",
    )
    orch.freeze("payload_drift")
    report = orch.rollback_to_legacy()
    assert report["active_route"] == "legacy"
    assert report["legacy_active"] is True
    assert report["sidecar_idle"] is True
    assert orch.authority == "legacy"
    assert orch.sidecar_idle is True
    assert report["evidence_retained"] >= 2
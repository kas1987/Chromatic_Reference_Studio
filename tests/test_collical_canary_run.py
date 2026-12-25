"""Authorized single canary gates, reconciliation, integrity, and rollback (#21)."""

from __future__ import annotations

import ast
import tempfile
from pathlib import Path

import pytest

from studio_review import collical_canary_run as canary
from tests.collical_rehearse_fixtures import MINI_API_PROMPT, MINI_WORKFLOW, make_baseline

REPO_ROOT = Path(__file__).resolve().parents[1]
CANARY_MODULE = REPO_ROOT / "src" / "studio_review" / "collical_canary_run.py"
_BANNED_ROOTS = frozenset({"comfy", "comfy_api", "folder_paths", "nodes"})

PINNED_REVISIONS = {
    "workflow_json": "sha-workflow-v1",
    "api_prompt": "sha-prompt-v1",
    "collical_contract": "sha-contract-v1",
}


def _live_auth() -> canary.LiveAuthorization:
    return canary.LiveAuthorization(
        ticket="21",
        phase="canary",
        authorized_by="owner",
        signed_off_at="2026-12-07T21:00:00Z",
        workflow_id="rehearse-mini-reflib",
    )


def _phase_sign_off() -> canary.PhaseSignOff:
    return canary.PhaseSignOff(
        phase="canary",
        signed_off_by="owner",
        signed_off_at="2026-12-07T21:00:00Z",
    )


def _orchestrator(
    *,
    state_path: Path | None = None,
    durable_state: bool = True,
    **overrides,
) -> canary.CanaryOrchestrator:
    if durable_state and state_path is None:
        state_path = Path(tempfile.mkdtemp(prefix="canary-orch-")) / "canary-state.json"
    elif not durable_state:
        state_path = None

    submissions: list[dict] = []

    def post_prompt(body: dict) -> dict:
        submissions.append(body)
        return {"prompt_id": "canary-prompt-1", "number": 1}

    def evidence_lookup(prompt_id: str) -> dict:
        return {
            "prompt_id": prompt_id,
            "run_id": "run-canary-1",
            "expected_run_id": "run-canary-1",
            "workflow_id": "rehearse-mini-reflib",
            "payload_fingerprint": make_baseline().payload_fingerprint,
            "source_revisions": dict(PINNED_REVISIONS),
        }

    defaults = {
        "router_probe": lambda: {"allowed": True, "reachable": True, "holder": "idle"},
        "cpu_gate": lambda _payload: {"ok": True},
        "evidence_gate": lambda: {"state": "ready"},
        "post_prompt": post_prompt,
        "queue_snapshot": lambda: {"queue_pending": [], "queue_running": []},
        "history_snapshot": lambda: {"by_client_id": {}},
        "drain_inflight": lambda: {"drained": 1},
        "evidence_lookup": evidence_lookup,
        "integrity_probe": lambda: {
            "human_review": {"intact": True, "row_count": 42},
            "plugin_trees": {"intact": True, "roots": ["chromatic_nodes"]},
        },
    }
    defaults.update(overrides)
    orch = canary.build_canary_orchestrator(
        baseline=make_baseline(),
        source_revisions=PINNED_REVISIONS,
        state_path=state_path,
        **defaults,
    )
    orch._test_submissions = submissions  # type: ignore[attr-defined]
    return orch


def _authorize(orch: canary.CanaryOrchestrator) -> None:
    orch.record_live_authorization(_live_auth())
    orch.record_phase_sign_off(_phase_sign_off())


def test_no_comfyui_runtime_imports_in_canary_runner():
    tree = ast.parse(CANARY_MODULE.read_text(encoding="utf-8"), filename=str(CANARY_MODULE))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                assert root not in _BANNED_ROOTS
        if isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".", 1)[0]
            assert root not in _BANNED_ROOTS


@pytest.mark.parametrize(
    "setup",
    [
        "no_auth",
        "auth_only",
        "signoff_only",
    ],
)
def test_denied_without_full_authorization_submits_zero_jobs(setup: str):
    orch = _orchestrator(durable_state=False)
    if setup == "auth_only":
        orch.record_live_authorization(_live_auth())
    elif setup == "signoff_only":
        with pytest.raises(ValueError, match="live authorization required"):
            orch.record_phase_sign_off(_phase_sign_off())

    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "denied"
    assert result["submissions"] == 0
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]


def test_authorized_canary_submits_exactly_one_job():
    orch = _orchestrator()
    _authorize(orch)
    first = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert first["state"] == "submitted"
    assert first["submissions"] == 1
    assert first["prompt_id"] == "canary-prompt-1"
    assert len(orch._test_submissions) == 1  # type: ignore[attr-defined]

    second = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client-2",
    )
    assert second["state"] == "denied"
    assert second["reason"] == "canary_already_consumed"
    assert len(orch._test_submissions) == 1  # type: ignore[attr-defined]


def test_reconcile_matches_run_identity_and_source_revisions():
    orch = _orchestrator()
    _authorize(orch)
    orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    report = orch.reconcile_canary_evidence()
    assert report["state"] == "reconciled"
    assert report["ok"] is True
    assert report["run_id"] == "run-canary-1"
    assert report["mismatches"] == []


def test_integrity_probe_verifies_human_review_and_plugin_trees():
    orch = _orchestrator()
    _authorize(orch)
    report = orch.verify_domain_integrity()
    assert report["ok"] is True
    assert report["human_review"]["intact"] is True
    assert report["plugin_trees"]["intact"] is True


def test_integrity_failure_before_dispatch_freezes_with_zero_submissions():
    orch = _orchestrator(
        integrity_probe=lambda: {
            "human_review": {"intact": False},
            "plugin_trees": {"intact": True},
        }
    )
    _authorize(orch)
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "integrity_failed"
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]
    assert orch.dispatch.frozen is True


def test_reconciliation_failure_rolls_back_to_legacy_idle_sidecar():
    orch = _orchestrator(
        evidence_lookup=lambda _pid: {
            "run_id": "run-wrong",
            "expected_run_id": "run-canary-1",
            "workflow_id": "rehearse-mini-reflib",
            "payload_fingerprint": make_baseline().payload_fingerprint,
            "source_revisions": dict(PINNED_REVISIONS),
        }
    )
    _authorize(orch)
    orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    out = orch.complete_canary_verification()
    assert out["state"] == "rolled_back"
    assert out["reason"] == "reconciliation_failed"
    rollback = out["rollback"]
    assert rollback["active_route"] == "legacy"
    assert rollback["legacy_active"] is True
    assert rollback["sidecar_idle"] is True
    assert orch.dispatch.authority == "legacy"


def test_complete_verification_succeeds_when_evidence_and_integrity_match():
    orch = _orchestrator()
    _authorize(orch)
    orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    out = orch.complete_canary_verification()
    assert out["state"] == "complete"
    assert out["submissions"] == 1
    assert orch.dispatch.authority == "sidecar"


def test_dispatch_gate_denial_still_submits_zero_jobs(tmp_path: Path):
    state_path = tmp_path / "canary-state.json"
    orch = _orchestrator(state_path=state_path, cpu_gate=lambda _p: {"ok": False})
    _authorize(orch)
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "cpu_gate_failed"
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]
    assert orch.canary_submitted is False
    assert orch.canary_pending_recovery is False
    persisted = canary.load_canary_state(state_path)
    assert persisted is not None
    assert persisted["status"] == "preflight_denied"
    assert persisted["dispatch_denied_reason"] == "cpu_gate_failed"


def test_live_dispatch_denied_when_durable_state_path_unset():
    orch = _orchestrator(durable_state=False)
    _authorize(orch)
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result == {
        "state": "denied",
        "reason": "durable_state_unset",
        "submissions": 0,
    }
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]


def test_post_prompt_ambiguous_persists_pending_post_not_preflight_denied(tmp_path: Path):
    state_path = tmp_path / "canary-state.json"

    def exploding_post(_body: dict) -> dict:
        raise OSError("connection reset")

    orch = _orchestrator(
        state_path=state_path,
        post_prompt=exploding_post,
        queue_snapshot=lambda: {"queue_pending": [], "queue_running": []},
        history_snapshot=lambda: {"by_client_id": {}},
    )
    _authorize(orch)
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "post_prompt_ambiguous"
    assert orch.canary_pending_recovery is True
    persisted = canary.load_canary_state(state_path)
    assert persisted is not None
    assert persisted["status"] == "pending_post"
    assert "dispatch_denied_reason" not in persisted


def test_restart_after_preflight_denied_allows_retry(tmp_path: Path):
    state_path = tmp_path / "canary-state.json"
    canary.persist_canary_state(
        state_path,
        {
            "status": "preflight_denied",
            "client_id": "canary-client",
            "workflow_id": "rehearse-mini-reflib",
            "ticket": "21",
            "phase": "canary",
            "dispatch_denied_reason": "cpu_gate_failed",
        },
    )
    orch = _orchestrator(state_path=state_path)
    _authorize(orch)
    assert orch.canary_submitted is False
    assert orch.canary_pending_recovery is False
    assert not state_path.is_file()
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "submitted"


def test_phase_sign_off_requires_live_authorization_first():
    orch = _orchestrator()
    with pytest.raises(ValueError, match="live authorization required"):
        orch.record_phase_sign_off(_phase_sign_off())


def test_dispatch_boundary_rejects_sign_off_before_authorization_time():
    orch = _orchestrator()
    orch.record_live_authorization(
        canary.LiveAuthorization(
            ticket="21",
            phase="canary",
            authorized_by="owner",
            signed_off_at="2026-12-07T22:00:00Z",
            workflow_id="rehearse-mini-reflib",
        )
    )
    orch.record_phase_sign_off(
        canary.PhaseSignOff(
            phase="canary",
            signed_off_by="owner",
            signed_off_at="2026-12-07T21:00:00Z",
        )
    )
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "authorization_invalid"
    assert "sign_off_before_authorization" in result["violations"]


def test_durable_state_written_before_post_prompt(tmp_path: Path):
    state_path = tmp_path / "canary-state.json"
    posted = {"called": False}

    def post_prompt(body: dict) -> dict:
        posted["called"] = True
        payload = canary.load_canary_state(state_path)
        assert payload is not None
        assert payload["status"] == "pending_post"
        assert payload["client_id"] == "canary-client"
        return {"prompt_id": "canary-prompt-1", "number": 1}

    orch = _orchestrator(state_path=state_path, post_prompt=post_prompt)
    _authorize(orch)
    orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert posted["called"] is True
    final = canary.load_canary_state(state_path)
    assert final is not None
    assert final["status"] == "submitted"
    assert final["prompt_id"] == "canary-prompt-1"


def test_restart_hydrates_consumed_canary_without_retry(tmp_path: Path):
    state_path = tmp_path / "canary-state.json"
    canary.persist_canary_state(
        state_path,
        {
            "status": "submitted",
            "client_id": "canary-client",
            "workflow_id": "rehearse-mini-reflib",
            "ticket": "21",
            "phase": "canary",
            "prompt_id": "canary-prompt-1",
        },
    )
    orch = _orchestrator(state_path=state_path)
    _authorize(orch)
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client-2",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "canary_already_consumed"
    assert len(orch._test_submissions) == 0  # type: ignore[attr-defined]


def test_workflow_id_parity_denied_before_dispatch():
    with pytest.raises(ValueError, match="workflow_id"):
        orch = _orchestrator()
        orch.record_live_authorization(
            canary.LiveAuthorization(
                ticket="21",
                phase="canary",
                authorized_by="owner",
                signed_off_at="2026-12-07T21:00:00Z",
                workflow_id="wrong-workflow",
            )
        )

    orch = _orchestrator()
    orch.revision_pin = canary.SourceRevisionPin(
        workflow_id="other-workflow",
        payload_fingerprint=make_baseline().payload_fingerprint,
        source_revisions=dict(PINNED_REVISIONS),
    )
    _authorize(orch)
    result = orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    assert result["state"] == "denied"
    assert result["reason"] == "baseline_drift"


def test_live_authorization_recorded_before_submission_event():
    orch = _orchestrator()
    _authorize(orch)
    orch.attempt_canary_dispatch(
        api_prompt=MINI_API_PROMPT,
        workflow=MINI_WORKFLOW,
        client_id="canary-client",
    )
    events = [entry["event"] for entry in orch.evidence_log]
    assert events.index("live_authorization_recorded") < events.index("canary_submitted")
    assert events.index("phase_sign_off_recorded") < events.index("canary_submitted")
"""Pinned rehearsal baseline for one flat seven-node KREA_BUS workflow."""

from __future__ import annotations

import json

from studio_review.collical_rehearse_dispatch import (
    DispatchBaseline,
    payload_fingerprint,
)

MINI_WORKFLOW = {
    "id": "rehearse-mini-reflib",
    "nodes": [
        {"id": 1, "type": "Chromatic_PromptSlot"},
        {"id": 2, "type": "Chromatic_PromptSlot"},
        {"id": 3, "type": "Chromatic_LoraPicker"},
        {"id": 4, "type": "Chromatic_ControlPacker"},
        {"id": 5, "type": "Chromatic_Krea2ControlDrive"},
        {"id": 6, "type": "Chromatic_Compiler"},
        {"id": 7, "type": "KSampler"},
    ],
    "links": [
        [1, 1, 0, 2, 0, "KREA_BUS"],
        [2, 2, 0, 3, 0, "KREA_BUS"],
        [3, 3, 0, 4, 0, "KREA_BUS"],
        [4, 4, 0, 5, 0, "KREA_BUS"],
        [5, 5, 0, 6, 0, "KREA_BUS"],
        [6, 6, 0, 7, 0, "KREA_BUS"],
    ],
}

MINI_API_PROMPT = {
    "1": {
        "class_type": "Chromatic_PromptSlot",
        "inputs": {"text": "subject anchor"},
    },
    "7": {
        "class_type": "KSampler",
        "inputs": {"seed": 1, "steps": 12, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple"},
    },
}


def make_baseline() -> DispatchBaseline:
    return DispatchBaseline(
        workflow_id="rehearse-mini-reflib",
        payload_fingerprint=payload_fingerprint(MINI_API_PROMPT),
        krea_bus_spine=(
            "Chromatic_PromptSlot",
            "Chromatic_PromptSlot",
            "Chromatic_LoraPicker",
            "Chromatic_ControlPacker",
            "Chromatic_Krea2ControlDrive",
            "Chromatic_Compiler",
            "KSampler",
        ),
    )


def baseline_json() -> str:
    return json.dumps(make_baseline().to_dict(), indent=2, sort_keys=True)
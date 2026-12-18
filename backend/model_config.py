"""
Which local model handles which job.

One place decides the models, instead of names scattered across the agent,
router and UI. Models are picked by *role* (general chat, code, vision) and by
the GPU's memory *tier*, so the same install works on a 6 GB laptop GPU and a
24 GB workstation. Every choice can be overridden with an environment variable.

    SOVEREIGN_TIER=medium               force a tier instead of auto-detecting
    SOVEREIGN_MODEL_GENERAL=qwen3:14b   override one role

Defaults are Ollama tags. Pull them with `python -m backend.setup_models`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

ROLES = ("general", "coder", "vision")


@dataclass(frozen=True)
class Tier:
    name: str
    min_vram_gb: float
    models: dict[str, str]
    note: str


# Ordered from largest to smallest. Sizes are for 4-bit quantised weights,
# leaving room for an 8K context window and the embedding model.
TIERS: tuple[Tier, ...] = (
    Tier(
        name="large",
        min_vram_gb=16,
        models={"general": "qwen3:14b", "coder": "qwen2.5-coder:14b", "vision": "qwen2.5vl:7b"},
        note="16 GB+ VRAM (RTX 4080/4090, A4000+)",
    ),
    Tier(
        name="medium",
        min_vram_gb=7.5,
        models={"general": "qwen3:8b", "coder": "qwen2.5-coder:7b", "vision": "qwen2.5vl:7b"},
        note="8-12 GB VRAM (most gaming laptops: RTX 4060/4070)",
    ),
    Tier(
        name="small",
        min_vram_gb=0,
        models={"general": "qwen3:4b", "coder": "qwen2.5-coder:3b", "vision": "qwen2.5vl:3b"},
        note="Under 8 GB VRAM, or CPU only",
    ),
)

TIERS_BY_NAME = {tier.name: tier for tier in TIERS}


def detect_vram_gb() -> float | None:
    """Total memory of the largest NVIDIA GPU, or None when there is none."""
    try:
        import pynvml

        pynvml.nvmlInit()
        sizes = [
            pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(i)).total
            for i in range(pynvml.nvmlDeviceGetCount())
        ]
        return max(sizes) / 1024**3 if sizes else None
    except Exception:
        return None


def select_tier(vram_gb: float | None = None, override: str | None = None) -> Tier:
    override = (override if override is not None else os.getenv("SOVEREIGN_TIER", "")).strip().lower()
    if override:
        if override not in TIERS_BY_NAME:
            raise ValueError(f"SOVEREIGN_TIER must be one of {sorted(TIERS_BY_NAME)}, got {override!r}")
        return TIERS_BY_NAME[override]
    if vram_gb is None:
        vram_gb = detect_vram_gb()
    if vram_gb is None:
        return TIERS_BY_NAME["small"]
    return next(tier for tier in TIERS if vram_gb >= tier.min_vram_gb)


_active: Tier | None = None


def active_tier() -> Tier:
    global _active
    if _active is None:
        _active = select_tier()
    return _active


def model_for(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"Unknown model role {role!r}; expected one of {ROLES}")
    return os.getenv(f"SOVEREIGN_MODEL_{role.upper()}") or active_tier().models[role]


def role_models() -> dict[str, str]:
    return {role: model_for(role) for role in ROLES}


def summary() -> dict:
    tier = active_tier()
    return {"tier": tier.name, "tier_note": tier.note, "models": role_models()}

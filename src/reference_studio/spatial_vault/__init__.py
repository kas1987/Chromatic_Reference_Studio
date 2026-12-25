"""3D/4D Spatial Vault ledger, clay-only validator, dHash dedup, and importer."""

from __future__ import annotations

from reference_studio.spatial_vault.clay_validator import (
    MAX_FLOOR_OFFSET_M,
    MAX_HEIGHT_M,
    MIN_HEIGHT_M,
    ClayValidationResult,
    validate_clay_glb,
)
from reference_studio.spatial_vault.dedup import (
    DEFAULT_DHASH_THRESHOLD,
    compute_depth_dhash,
    dhash_hamming,
)
from reference_studio.spatial_vault.importer import (
    LEGACY_BUCKET_MAP,
    import_existing_assets,
    map_interaction_bucket,
)
from reference_studio.spatial_vault.miner import (
    DEFAULT_MIN_SHARPNESS,
    ExtractionCandidate,
    GpuMutexStatus,
    check_gpu_mutex,
    mine_spatial_rigs,
    parse_router_status,
    query_mining_candidates,
)
from reference_studio.spatial_vault.schema import (
    CONFIDENCE_TIERS,
    DEFAULT_VAULT_SUBDIR,
    QUADRANT_FITS,
    SOURCE_TYPES,
    VAULT_DB_FILENAME,
    VAULT_SUBDIRS,
    SpatialVaultDB,
    build_schema_sql,
    normalize_rel_path,
    sha256_file,
)
from reference_studio.spatial_vault.sequences_4d import (
    DEFAULT_MAX_KEYFRAMES,
    VALID_MOTION_PHASES,
    TrajectoryValidationResult,
    ingest_4d_clip_dir,
    validate_trajectory_npz,
)

__all__ = [
    "CONFIDENCE_TIERS",
    "ClayValidationResult",
    "DEFAULT_DHASH_THRESHOLD",
    "DEFAULT_MAX_KEYFRAMES",
    "DEFAULT_MIN_SHARPNESS",
    "DEFAULT_VAULT_SUBDIR",
    "ExtractionCandidate",
    "GpuMutexStatus",
    "LEGACY_BUCKET_MAP",
    "MAX_FLOOR_OFFSET_M",
    "MAX_HEIGHT_M",
    "MIN_HEIGHT_M",
    "QUADRANT_FITS",
    "SOURCE_TYPES",
    "SpatialVaultDB",
    "TrajectoryValidationResult",
    "VALID_MOTION_PHASES",
    "VAULT_DB_FILENAME",
    "VAULT_SUBDIRS",
    "build_schema_sql",
    "check_gpu_mutex",
    "compute_depth_dhash",
    "dhash_hamming",
    "import_existing_assets",
    "ingest_4d_clip_dir",
    "map_interaction_bucket",
    "mine_spatial_rigs",
    "normalize_rel_path",
    "parse_router_status",
    "query_mining_candidates",
    "sha256_file",
    "validate_clay_glb",
    "validate_trajectory_npz",
]

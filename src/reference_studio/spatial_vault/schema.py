"""SQLite WAL ledger and directory layout for D:\\.116_Ref_Media\\spatial_vault\\."""

from __future__ import annotations

import hashlib
import math
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reference_studio.acts import CANONICAL_ACTS
from reference_studio.path_guard import safe_output_path
from reference_studio.spatial_vault.dedup import DEFAULT_DHASH_THRESHOLD, dhash_hamming

DEFAULT_VAULT_SUBDIR = "spatial_vault"
VAULT_DB_FILENAME = "spatial_vault.db"

VAULT_SUBDIRS: tuple[str, ...] = (
    "01_meshes_3d/parametric_quadrants",
    "01_meshes_3d/single_subject/stand",
    "01_meshes_3d/single_subject/lean",
    "01_meshes_3d/single_subject/all-fours",
    "01_meshes_3d/single_subject/side-lie",
    "01_meshes_3d/single_subject/unclassified",
    "01_meshes_3d/multi_subject/hands_and_feet",
    "01_meshes_3d/multi_subject/oral",
    "01_meshes_3d/multi_subject/one_site_penetration",
    "01_meshes_3d/multi_subject/multi_insertion",
    "02_sequences_4d",
    "maps/depth",
    "maps/normal",
    "maps/pose",
    "maps/depth_tags",
)

SOURCE_TYPES: tuple[str, ...] = (
    "parametric_quadrant",
    "sam3d_extract",
    "hmr2_extract",
    "4d_keyframe",
)

QUADRANT_FITS: tuple[str, ...] = ("Q1", "Q2", "Q3", "Q4", "unassigned")
CONFIDENCE_TIERS: tuple[str, ...] = ("high", "medium", "low", "abstained")


def _sql_in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def build_schema_sql() -> str:
    """Return canonical DDL for spatial_vault.db using single-sourced CANONICAL_ACTS."""
    acts_sql = _sql_in_list(CANONICAL_ACTS)
    sources_sql = _sql_in_list(SOURCE_TYPES)
    quads_sql = _sql_in_list(QUADRANT_FITS)
    tiers_sql = _sql_in_list(CONFIDENCE_TIERS)
    return f"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS spatial_rig_3d (
    rig_id TEXT PRIMARY KEY NOT NULL,
    mesh_sha256 TEXT NOT NULL UNIQUE,
    glb_rel_path TEXT NOT NULL UNIQUE,
    source_type TEXT NOT NULL CHECK (source_type IN ({sources_sql})),
    source_image_sha256 TEXT,
    quadrant_fit TEXT NOT NULL DEFAULT 'unassigned' CHECK (quadrant_fit IN ({quads_sql})),
    interaction_bucket TEXT NOT NULL CHECK (interaction_bucket IN ({acts_sql})),
    pose_tag TEXT NOT NULL,
    subject_count INTEGER NOT NULL DEFAULT 1 CHECK (subject_count >= 1),
    height_m REAL NOT NULL,
    torso_pitch_deg REAL,
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),
    written_by TEXT NOT NULL DEFAULT 'init_spatial_vault',
    source_evidence TEXT NOT NULL DEFAULT '',
    confidence_tier TEXT NOT NULL DEFAULT 'high' CHECK (confidence_tier IN ({tiers_sql})),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rig_rendered_pass (
    pass_id TEXT PRIMARY KEY NOT NULL,
    rig_id TEXT NOT NULL REFERENCES spatial_rig_3d(rig_id) ON DELETE CASCADE,
    preset_id TEXT NOT NULL,
    focal_mm REAL NOT NULL,
    camera_pitch_deg REAL NOT NULL,
    camera_yaw_deg REAL NOT NULL,
    foreground_fill_pct REAL NOT NULL,
    foreshortening_ratio REAL NOT NULL,
    depth_16bit_rel_path TEXT NOT NULL,
    normal_map_rel_path TEXT NOT NULL,
    pose_map_rel_path TEXT,
    depth_tag_rel_path TEXT,
    depth_dhash TEXT,
    UNIQUE(rig_id, preset_id)
);

CREATE TABLE IF NOT EXISTS spatial_sequence_4d (
    seq_id TEXT PRIMARY KEY NOT NULL,
    source_video_rel_path TEXT NOT NULL,
    extractor_model TEXT NOT NULL,
    fps REAL NOT NULL CHECK (fps > 0),
    total_frames INTEGER NOT NULL CHECK (total_frames >= 1),
    trajectory_npz_rel_path TEXT NOT NULL,
    motion_tags_json TEXT NOT NULL CHECK (json_valid(motion_tags_json)),
    written_by TEXT NOT NULL DEFAULT 'init_spatial_vault',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sequence_4d_keyframe (
    seq_id TEXT NOT NULL REFERENCES spatial_sequence_4d(seq_id) ON DELETE CASCADE,
    frame_idx INTEGER NOT NULL CHECK (frame_idx >= 0),
    timestamp_sec REAL NOT NULL CHECK (timestamp_sec >= 0.0),
    motion_phase TEXT NOT NULL CHECK (
        motion_phase IN ('onset', 'mid_transition', 'peak_hold', 'settle')
    ),
    rig_id TEXT NOT NULL REFERENCES spatial_rig_3d(rig_id) ON DELETE CASCADE,
    PRIMARY KEY (seq_id, frame_idx)
);

CREATE INDEX IF NOT EXISTS idx_spatial_rig_lookup
    ON spatial_rig_3d (quadrant_fit, interaction_bucket, pose_tag, is_verified);

CREATE INDEX IF NOT EXISTS idx_rig_pass_preset
    ON rig_rendered_pass (preset_id, focal_mm, camera_pitch_deg);
"""


def sha256_file(path: str | Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def normalize_rel_path(vault_root: Path, path: Path) -> str:
    """Return a POSIX-style path relative to vault_root, rejecting escapes."""
    resolved_root = vault_root.resolve()
    resolved_path = path.resolve()
    rel = resolved_path.relative_to(resolved_root).as_posix()
    safe_output_path(resolved_root, rel)
    return rel


class SpatialVaultDB:
    """Read/write owner interface for spatial_vault.db (Chromatic_Reference_Studio)."""

    def __init__(self, vault_root: str | Path) -> None:
        self.vault_root = Path(vault_root).resolve()
        self.db_path = safe_output_path(self.vault_root, VAULT_DB_FILENAME)
        self._transaction: sqlite3.Connection | None = None

    def relative(self, raw: str) -> str:
        path = safe_output_path(self.vault_root, raw)
        return path.relative_to(self.vault_root).as_posix()

    @contextmanager
    def _writer(self) -> Iterator[sqlite3.Connection]:
        if self._transaction is not None:
            yield self._transaction
            return
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[SpatialVaultDB]:
        """Group sequence, rig and keyframe updates on one short-lived writer."""
        with self._writer() as conn:
            scoped = SpatialVaultDB(self.vault_root)
            scoped._transaction = conn
            yield scoped

    def rig_for_mesh(self, sha: str) -> str | None:
        with self._writer() as conn:
            row = conn.execute(
                "SELECT rig_id FROM spatial_rig_3d WHERE mesh_sha256 = ?", (sha,)
            ).fetchone()
            return row[0] if row else None

    def ensure_layout(self) -> None:
        """Create canonical spatial_vault subdirectories idempotently."""
        self.vault_root.mkdir(parents=True, exist_ok=True)
        for sub in VAULT_SUBDIRS:
            safe_output_path(self.vault_root, sub).mkdir(parents=True, exist_ok=True)

    def connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        if read_only:
            uri = f"{self.db_path.as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
        else:
            self.vault_root.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.db_path)
            conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.row_factory = sqlite3.Row
        return conn

    def initialize(self) -> None:
        """Create directory layout and apply idempotent WAL schema."""
        self.ensure_layout()
        with closing(self.connect()) as conn:
            conn.executescript(build_schema_sql())

    def register_rig(
        self,
        *,
        rig_id: str,
        mesh_sha256: str,
        glb_rel_path: str,
        source_type: str,
        interaction_bucket: str,
        pose_tag: str,
        height_m: float,
        is_verified: bool,
        quadrant_fit: str = "unassigned",
        source_image_sha256: str | None = None,
        subject_count: int = 1,
        torso_pitch_deg: float | None = None,
        written_by: str = "init_spatial_vault",
        source_evidence: str = "",
        confidence_tier: str = "high",
        created_at: str | None = None,
    ) -> str:
        """Insert or update a canonical 3D rig. Returns 'inserted' or 'updated'."""
        glb_rel_path = self.relative(glb_rel_path)
        if not math.isfinite(height_m):
            raise ValueError("Invalid height")
        ts = created_at or utc_now_iso()
        with self._writer() as conn:
            existing = conn.execute(
                "SELECT rig_id, mesh_sha256 FROM spatial_rig_3d "
                "WHERE rig_id = ? OR mesh_sha256 = ?",
                (rig_id, mesh_sha256),
            ).fetchone()
            if existing is not None:
                if existing["rig_id"] != rig_id or existing["mesh_sha256"] != mesh_sha256:
                    raise ValueError("Rig ID and mesh hash identify different meshes")
                conn.execute(
                    """
                    UPDATE spatial_rig_3d
                    SET glb_rel_path = ?,
                        source_type = ?,
                        source_image_sha256 = ?,
                        quadrant_fit = ?,
                        interaction_bucket = ?,
                        pose_tag = ?,
                        subject_count = ?,
                        height_m = ?,
                        torso_pitch_deg = ?,
                        is_verified = ?,
                        written_by = ?,
                        source_evidence = ?,
                        confidence_tier = ?
                    WHERE rig_id = ?
                    """,
                    (
                        glb_rel_path,
                        source_type,
                        source_image_sha256,
                        quadrant_fit,
                        interaction_bucket,
                        pose_tag,
                        subject_count,
                        height_m,
                        torso_pitch_deg,
                        1 if is_verified else 0,
                        written_by,
                        source_evidence,
                        confidence_tier,
                        existing["rig_id"],
                    ),
                )
                return "updated"

            conn.execute(
                """
                INSERT INTO spatial_rig_3d (
                    rig_id, mesh_sha256, glb_rel_path, source_type,
                    source_image_sha256, quadrant_fit, interaction_bucket, pose_tag,
                    subject_count, height_m, torso_pitch_deg, is_verified,
                    written_by, source_evidence, confidence_tier, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rig_id,
                    mesh_sha256,
                    glb_rel_path,
                    source_type,
                    source_image_sha256,
                    quadrant_fit,
                    interaction_bucket,
                    pose_tag,
                    subject_count,
                    height_m,
                    torso_pitch_deg,
                    1 if is_verified else 0,
                    written_by,
                    source_evidence,
                    confidence_tier,
                    ts,
                ),
            )
            return "inserted"

    def find_duplicate_pass(
        self,
        *,
        rig_id: str,
        preset_id: str,
        depth_dhash: str | None,
        threshold: int = DEFAULT_DHASH_THRESHOLD,
    ) -> dict[str, Any] | None:
        """Check for near-duplicate depth pass within same (quadrant, bucket, pose, preset).

        Exempts source_type == 'parametric_quadrant' so canonical Q1-Q4 mannequins
        are never dropped even when their depth silhouettes are close.
        """
        if not depth_dhash:
            return None
        dhash_hamming(depth_dhash, depth_dhash)
        if not 0 <= threshold <= 64:
            raise ValueError("dHash threshold must be in 0..64")
        if self._transaction is None:
            with closing(self.connect(read_only=True)) as conn:
                return self._duplicate(conn, rig_id, preset_id, depth_dhash, threshold)
        return self._duplicate(self._transaction, rig_id, preset_id, depth_dhash, threshold)

    @staticmethod
    def _duplicate(
        conn: sqlite3.Connection, rig_id: str, preset_id: str, depth_dhash: str, threshold: int
    ) -> dict[str, Any] | None:
        rig = conn.execute(
            """
            SELECT source_type, quadrant_fit, interaction_bucket, pose_tag
            FROM spatial_rig_3d
            WHERE rig_id = ?
            """,
            (rig_id,),
        ).fetchone()
        if rig is None or rig["source_type"] == "parametric_quadrant":
            return None

        peers = conn.execute(
            """
            SELECT p.pass_id, p.rig_id, p.depth_dhash
            FROM rig_rendered_pass p
            JOIN spatial_rig_3d r ON r.rig_id = p.rig_id
            WHERE p.preset_id = ?
              AND p.rig_id != ?
              AND r.source_type != 'parametric_quadrant'
              AND r.is_verified = 1
              AND p.depth_dhash IS NOT NULL
              AND r.quadrant_fit = ?
              AND r.interaction_bucket = ?
              AND r.pose_tag = ?
            """,
            (
                preset_id,
                rig_id,
                rig["quadrant_fit"],
                rig["interaction_bucket"],
                rig["pose_tag"],
            ),
        ).fetchall()

        for peer in peers:
            dist = dhash_hamming(depth_dhash, peer["depth_dhash"])
            if dist <= threshold:
                return {
                    "pass_id": peer["pass_id"],
                    "rig_id": peer["rig_id"],
                    "hamming_distance": dist,
                }
        return None

    def register_rendered_pass(
        self,
        *,
        pass_id: str,
        rig_id: str,
        preset_id: str,
        focal_mm: float,
        camera_pitch_deg: float,
        camera_yaw_deg: float,
        foreground_fill_pct: float,
        foreshortening_ratio: float,
        depth_16bit_rel_path: str,
        normal_map_rel_path: str,
        pose_map_rel_path: str | None = None,
        depth_tag_rel_path: str | None = None,
        depth_dhash: str | None = None,
        dedup_threshold: int = DEFAULT_DHASH_THRESHOLD,
    ) -> tuple[str, dict[str, Any] | None]:
        """Register a rendered 2D pass with optional dHash dedup.

        Returns ('inserted' | 'updated' | 'skipped_duplicate', duplicate_info).
        """
        depth_16bit_rel_path = self.relative(depth_16bit_rel_path)
        normal_map_rel_path = self.relative(normal_map_rel_path)
        if pose_map_rel_path is not None:
            pose_map_rel_path = self.relative(pose_map_rel_path)
        if depth_tag_rel_path is not None:
            depth_tag_rel_path = self.relative(depth_tag_rel_path)
        metrics = (
            focal_mm,
            camera_pitch_deg,
            camera_yaw_deg,
            foreground_fill_pct,
            foreshortening_ratio,
        )
        if not all(math.isfinite(v) for v in metrics) or focal_mm <= 0:
            raise ValueError("Invalid camera or spatial metrics")
        with self.transaction() as tx:
            conn = tx._transaction
            assert conn is not None
            existing = conn.execute(
                """
                SELECT pass_id, rig_id, preset_id FROM rig_rendered_pass
                WHERE pass_id = ? OR (rig_id = ? AND preset_id = ?)
                """,
                (pass_id, rig_id, preset_id),
            ).fetchone()
            if existing is not None and tuple(existing) != (pass_id, rig_id, preset_id):
                raise ValueError("Pass ID and rig/preset identify different passes")
            dup = tx.find_duplicate_pass(
                rig_id=rig_id,
                preset_id=preset_id,
                depth_dhash=depth_dhash,
                threshold=dedup_threshold,
            )
            if dup is not None:
                return "skipped_duplicate", dup
            if existing is not None:
                conn.execute(
                    """
                    UPDATE rig_rendered_pass
                    SET focal_mm = ?,
                        camera_pitch_deg = ?,
                        camera_yaw_deg = ?,
                        foreground_fill_pct = ?,
                        foreshortening_ratio = ?,
                        depth_16bit_rel_path = ?,
                        normal_map_rel_path = ?,
                        pose_map_rel_path = ?,
                        depth_tag_rel_path = ?,
                        depth_dhash = ?
                    WHERE pass_id = ?
                    """,
                    (
                        focal_mm,
                        camera_pitch_deg,
                        camera_yaw_deg,
                        foreground_fill_pct,
                        foreshortening_ratio,
                        depth_16bit_rel_path,
                        normal_map_rel_path,
                        pose_map_rel_path,
                        depth_tag_rel_path,
                        depth_dhash,
                        existing["pass_id"],
                    ),
                )
                return "updated", None

            conn.execute(
                """
                INSERT INTO rig_rendered_pass (
                    pass_id, rig_id, preset_id, focal_mm, camera_pitch_deg,
                    camera_yaw_deg, foreground_fill_pct, foreshortening_ratio,
                    depth_16bit_rel_path, normal_map_rel_path, pose_map_rel_path,
                    depth_tag_rel_path, depth_dhash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pass_id,
                    rig_id,
                    preset_id,
                    focal_mm,
                    camera_pitch_deg,
                    camera_yaw_deg,
                    foreground_fill_pct,
                    foreshortening_ratio,
                    depth_16bit_rel_path,
                    normal_map_rel_path,
                    pose_map_rel_path,
                    depth_tag_rel_path,
                    depth_dhash,
                ),
            )
            return "inserted", None

    def query_passes(
        self,
        *,
        quadrant_fit: str | None = None,
        interaction_bucket: str | None = None,
        pose_tag: str | None = None,
        preset_id: str | None = None,
        max_focal_mm: float | None = None,
        max_pitch_deg: float | None = None,
        verified_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Query rendered passes for KREA_BUS / :8199 consumers."""
        clauses = ["1=1"]
        params: list[Any] = []
        if verified_only:
            clauses.append("r.is_verified = 1")
        if quadrant_fit:
            clauses.append("r.quadrant_fit = ?")
            params.append(quadrant_fit)
        if interaction_bucket:
            clauses.append("r.interaction_bucket = ?")
            params.append(interaction_bucket)
        if pose_tag:
            clauses.append("r.pose_tag = ?")
            params.append(pose_tag)
        if preset_id:
            clauses.append("p.preset_id = ?")
            params.append(preset_id)
        if max_focal_mm is not None:
            clauses.append("p.focal_mm <= ?")
            params.append(float(max_focal_mm))
        if max_pitch_deg is not None:
            clauses.append("p.camera_pitch_deg <= ?")
            params.append(float(max_pitch_deg))

        sql = f"""
            SELECT p.*, r.quadrant_fit, r.interaction_bucket, r.pose_tag,
                   r.source_type, r.height_m, r.is_verified, r.glb_rel_path
            FROM rig_rendered_pass p
            JOIN spatial_rig_3d r ON r.rig_id = p.rig_id
            WHERE {" AND ".join(clauses)}
            ORDER BY r.quadrant_fit ASC, p.preset_id ASC, p.pass_id ASC
        """
        with closing(self.connect(read_only=True)) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def resolve_best_pass(
        self,
        *,
        quadrant_fit: str | None = None,
        interaction_bucket: str | None = None,
        pose_tag: str | None = None,
        preset_id: str | None = None,
        focal_mm: float | None = None,
        camera_pitch_deg: float | None = None,
    ) -> dict[str, Any] | None:
        """Compiler-style tiered lookup returning 1 verified pass or None.

        Tiers:
          1. exact: verified pass matching all provided (quadrant, bucket, pose, preset)
          2. quadrant_preset_fallback: parametric_quadrant pass matching (quadrant, preset)
          3. quadrant_camera_nearest: parametric_quadrant pass nearest to (focal_mm, pitch_deg)
        """
        if not self.db_path.is_file():
            return None

        # Tier 1: exact match across requested criteria (only when at least one criterion is set).
        if any(v is not None for v in (quadrant_fit, interaction_bucket, pose_tag, preset_id)):
            exact_hits = self.query_passes(
                quadrant_fit=quadrant_fit,
                interaction_bucket=interaction_bucket,
                pose_tag=pose_tag,
                preset_id=preset_id,
                verified_only=True,
            )
            if exact_hits:
                hit = dict(exact_hits[0])
                hit["match_tier"] = "exact"
                return hit

        # Tier 2: parametric_quadrant fallback on (quadrant_fit, preset_id).
        if preset_id:
            with closing(self.connect(read_only=True)) as conn:
                clauses = [
                    "r.is_verified = 1",
                    "r.source_type = 'parametric_quadrant'",
                    "p.preset_id = ?",
                ]
                params: list[Any] = [preset_id]
                if quadrant_fit:
                    clauses.append("r.quadrant_fit = ?")
                    params.append(quadrant_fit)
                row = conn.execute(
                    f"""
                    SELECT p.*, r.quadrant_fit, r.interaction_bucket, r.pose_tag,
                           r.source_type, r.height_m, r.is_verified, r.glb_rel_path
                    FROM rig_rendered_pass p
                    JOIN spatial_rig_3d r ON r.rig_id = p.rig_id
                    WHERE {" AND ".join(clauses)}
                    ORDER BY r.quadrant_fit ASC, p.pass_id ASC
                    LIMIT 1
                    """,
                    params,
                ).fetchone()
                if row is not None:
                    hit = dict(row)
                    hit["match_tier"] = "quadrant_preset_fallback"
                    return hit

        # Tier 3: nearest (focal_mm, camera_pitch_deg) on parametric_quadrant.
        if focal_mm is not None or camera_pitch_deg is not None:
            with closing(self.connect(read_only=True)) as conn:
                clauses = ["r.is_verified = 1", "r.source_type = 'parametric_quadrant'"]
                params = []
                if quadrant_fit:
                    clauses.append("r.quadrant_fit = ?")
                    params.append(quadrant_fit)
                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT p.*, r.quadrant_fit, r.interaction_bucket, r.pose_tag,
                               r.source_type, r.height_m, r.is_verified, r.glb_rel_path
                        FROM rig_rendered_pass p
                        JOIN spatial_rig_3d r ON r.rig_id = p.rig_id
                        WHERE {" AND ".join(clauses)}
                        ORDER BY r.quadrant_fit ASC, p.pass_id ASC
                        """,
                        params,
                    ).fetchall()
                ]
            if rows:

                def _score(cand: dict[str, Any]) -> float:
                    dist = 0.0
                    if focal_mm is not None:
                        dist += abs(float(cand["focal_mm"]) - float(focal_mm)) / 10.0
                    if camera_pitch_deg is not None:
                        pitch_delta = abs(float(cand["camera_pitch_deg"]) - float(camera_pitch_deg))
                        dist += pitch_delta / 15.0
                    return dist

                best = min(rows, key=_score)
                best["match_tier"] = "quadrant_camera_nearest"
                return best

        return None

    def available_facets(self) -> dict[str, list[str]]:
        """Return distinct quadrants, buckets, poses, and presets for UI/API filters."""
        if not self.db_path.is_file():
            return {"quadrants": [], "interaction_buckets": [], "pose_tags": [], "presets": []}
        with closing(self.connect(read_only=True)) as conn:
            quads = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT quadrant_fit FROM spatial_rig_3d ORDER BY quadrant_fit"
                ).fetchall()
            ]
            buckets = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT interaction_bucket FROM spatial_rig_3d "
                    "ORDER BY interaction_bucket"
                ).fetchall()
            ]
            poses = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT pose_tag FROM spatial_rig_3d ORDER BY pose_tag"
                ).fetchall()
            ]
            presets = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT preset_id FROM rig_rendered_pass ORDER BY preset_id"
                ).fetchall()
            ]
        return {
            "quadrants": quads,
            "interaction_buckets": buckets,
            "pose_tags": poses,
            "presets": presets,
        }

    def register_sequence_4d(
        self,
        *,
        seq_id: str,
        source_video_rel_path: str,
        extractor_model: str,
        fps: float,
        total_frames: int,
        trajectory_npz_rel_path: str,
        motion_tags: list[str] | dict[str, Any] | str,
        written_by: str = "ingest_4d_sequence",
        created_at: str | None = None,
    ) -> str:
        """Insert or update a 4D motion sequence. Returns 'inserted' or 'updated'."""
        import json

        source_video_rel_path = self.relative(source_video_rel_path)
        trajectory_npz_rel_path = self.relative(trajectory_npz_rel_path)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("Invalid sequence fps")
        tags_json = motion_tags if isinstance(motion_tags, str) else json.dumps(motion_tags)
        ts = created_at or utc_now_iso()
        with self._writer() as conn:
            existing = conn.execute(
                "SELECT seq_id FROM spatial_sequence_4d WHERE seq_id = ?",
                (seq_id,),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    """
                    UPDATE spatial_sequence_4d
                    SET source_video_rel_path = ?,
                        extractor_model = ?,
                        fps = ?,
                        total_frames = ?,
                        trajectory_npz_rel_path = ?,
                        motion_tags_json = ?,
                        written_by = ?
                    WHERE seq_id = ?
                    """,
                    (
                        source_video_rel_path,
                        extractor_model,
                        float(fps),
                        int(total_frames),
                        trajectory_npz_rel_path,
                        tags_json,
                        written_by,
                        seq_id,
                    ),
                )
                return "updated"

            conn.execute(
                """
                INSERT INTO spatial_sequence_4d (
                    seq_id, source_video_rel_path, extractor_model, fps,
                    total_frames, trajectory_npz_rel_path, motion_tags_json,
                    written_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seq_id,
                    source_video_rel_path,
                    extractor_model,
                    float(fps),
                    int(total_frames),
                    trajectory_npz_rel_path,
                    tags_json,
                    written_by,
                    ts,
                ),
            )
            return "inserted"

    def register_keyframe_4d(
        self,
        *,
        seq_id: str,
        frame_idx: int,
        timestamp_sec: float,
        motion_phase: str,
        rig_id: str,
    ) -> str:
        """Link a specific timestamp in a 4D sequence to a canonical 3D rig."""
        with self._writer() as conn:
            total = conn.execute(
                "SELECT total_frames FROM spatial_sequence_4d WHERE seq_id = ?", (seq_id,)
            ).fetchone()
            if total is None or not 0 <= frame_idx < total[0]:
                raise ValueError("Invalid keyframe index")
            if not math.isfinite(timestamp_sec) or timestamp_sec < 0:
                raise ValueError("Invalid keyframe timestamp")
            existing = conn.execute(
                "SELECT 1 FROM sequence_4d_keyframe WHERE seq_id = ? AND frame_idx = ?",
                (seq_id, int(frame_idx)),
            ).fetchone()
            if existing is not None:
                conn.execute(
                    """
                    UPDATE sequence_4d_keyframe
                    SET timestamp_sec = ?, motion_phase = ?, rig_id = ?
                    WHERE seq_id = ? AND frame_idx = ?
                    """,
                    (float(timestamp_sec), motion_phase, rig_id, seq_id, int(frame_idx)),
                )
                return "updated"

            conn.execute(
                """
                INSERT INTO sequence_4d_keyframe (
                    seq_id, frame_idx, timestamp_sec, motion_phase, rig_id
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (seq_id, int(frame_idx), float(timestamp_sec), motion_phase, rig_id),
            )
            return "inserted"

    def query_sequences_4d(
        self, *, seq_id: str | None = None, motion_phase: str | None = None
    ) -> list[dict[str, Any]]:
        """Return 4D sequences with nested keyframe rig records (?mode=ro)."""
        import json

        if not self.db_path.is_file():
            return []
        with closing(self.connect(read_only=True)) as conn:
            if seq_id:
                seqs = conn.execute(
                    "SELECT * FROM spatial_sequence_4d WHERE seq_id = ? ORDER BY seq_id",
                    (seq_id,),
                ).fetchall()
            else:
                seqs = conn.execute(
                    "SELECT * FROM spatial_sequence_4d ORDER BY created_at DESC, seq_id ASC"
                ).fetchall()

            results: list[dict[str, Any]] = []
            for s in seqs:
                item = dict(s)
                item["motion_tags"] = json.loads(item["motion_tags_json"])
                kf_clauses = ["k.seq_id = ?"]
                kf_params: list[Any] = [item["seq_id"]]
                if motion_phase:
                    kf_clauses.append("k.motion_phase = ?")
                    kf_params.append(motion_phase)
                kfs = conn.execute(
                    f"""
                    SELECT k.frame_idx, k.timestamp_sec, k.motion_phase, k.rig_id,
                           r.glb_rel_path, r.interaction_bucket, r.pose_tag,
                           r.height_m, r.is_verified
                    FROM sequence_4d_keyframe k
                    JOIN spatial_rig_3d r ON r.rig_id = k.rig_id
                    WHERE {" AND ".join(kf_clauses)}
                    ORDER BY k.frame_idx ASC
                    """,
                    kf_params,
                ).fetchall()
                item["keyframes"] = [dict(k) for k in kfs]
                if motion_phase and not item["keyframes"]:
                    continue
                results.append(item)
            return results

    def summary(self) -> dict[str, Any]:
        """Return compact ledger counts for CLI / diagnostics."""
        with closing(self.connect(read_only=True)) as conn:
            rigs_total = conn.execute("SELECT COUNT(*) FROM spatial_rig_3d").fetchone()[0]
            rigs_verified = conn.execute(
                "SELECT COUNT(*) FROM spatial_rig_3d WHERE is_verified = 1"
            ).fetchone()[0]
            passes_total = conn.execute("SELECT COUNT(*) FROM rig_rendered_pass").fetchone()[0]
            seqs_total = conn.execute("SELECT COUNT(*) FROM spatial_sequence_4d").fetchone()[0]
            keyframes_total = conn.execute("SELECT COUNT(*) FROM sequence_4d_keyframe").fetchone()[
                0
            ]
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        return {
            "db_path": str(self.db_path),
            "journal_mode": journal_mode,
            "rigs_total": rigs_total,
            "rigs_verified": rigs_verified,
            "passes_total": passes_total,
            "sequences_4d_total": seqs_total,
            "keyframes_4d_total": keyframes_total,
        }

"""Deterministic version, lineage and cache-invalidation contracts.

The registry is a local content-addressed catalogue.  It records semantic
versions and hashes together so historical runs can refer to an immutable
versioned input rather than relying on a mutable ``latest`` alias.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Iterable, Mapping

from etf_cockpit.core.atomic_io import atomic_write_json, json_payload, unchanged_on_disk, wait_for_atomic_group
from etf_cockpit.core.paths import DERIVED_DIR, ROOT


REGISTRY_SCHEMA_VERSION = "1.0"
REGISTRY_VERSION = "1.0.0"
VERSION_REGISTRY_PATH = DERIVED_DIR / "version_registry.json"
RUN_MANIFEST_DIR = DERIVED_DIR / "run_manifests"
_SEMVER_RE = re.compile(r"^(?:v)?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class VersionRegistryError(ValueError):
    """Raised when a registry or run manifest is invalid or unverifiable."""


@dataclass(frozen=True)
class VersionRecord:
    artifact_id: str
    kind: str
    version: str
    content_hash: str
    source: str
    available: bool
    dependencies: tuple[str, ...] = ()
    compatibility: str = "compatible"
    deprecated: bool = False
    requires_rebuild: bool = True
    metadata: Mapping[str, Any] | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "artifact_id": self.artifact_id,
            "kind": self.kind,
            "version": self.version,
            "content_hash": self.content_hash,
            "source": self.source,
            "available": self.available,
            "dependencies": list(self.dependencies),
            "compatibility": self.compatibility,
            "deprecated": self.deprecated,
            "requires_rebuild": self.requires_rebuild,
            "metadata": dict(self.metadata or {}),
        }


def parse_semver(value: str) -> tuple[int, int, int]:
    """Parse a strict semantic version, accepting an optional ``v`` prefix."""

    match = _SEMVER_RE.fullmatch(str(value).strip())
    if match is None:
        raise VersionRegistryError(f"invalid semantic version: {value!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def build_version_registry(root: Path | None = None, *, code_revision: str | None = None) -> dict[str, object]:
    root = Path(root) if root is not None else ROOT
    records = _build_records(root)
    graph = {
        "nodes": [record.artifact_id for record in records],
        "edges": [
            {"from": dependency, "to": record.artifact_id}
            for record in records
            for dependency in record.dependencies
        ],
    }
    payload: dict[str, object] = {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "registry_version": REGISTRY_VERSION,
        "repository_revision": str(code_revision or os.getenv("ETF_COCKPIT_REVISION") or "unknown"),
        "records": [record.as_dict() for record in records],
        "dependency_graph": graph,
        "compatibility": {
            "historical_versions_readable": True,
            "forward_only_migrations": True,
            "mutable_latest_is_not_historical_authority": True,
        },
        "immutable_after_run": True,
        "execution_allowed": False,
    }
    signature = _payload_hash(payload)
    return {**payload, "registry_signature": signature}


def write_version_registry(
    root: Path | None = None,
    *,
    code_revision: str | None = None,
) -> Path:
    root = Path(root) if root is not None else ROOT
    destination = root / "data" / "derived" / "version_registry.json"
    payload = build_version_registry(root, code_revision=code_revision)
    if not unchanged_on_disk({destination: json_payload(payload)}):
        atomic_write_json(destination, payload)
    return destination


def load_version_registry(path: Path | None = None) -> dict[str, object]:
    candidate = Path(path) if path is not None else VERSION_REGISTRY_PATH
    if not candidate.is_file():
        raise VersionRegistryError(f"version registry is unavailable: {candidate}")
    try:
        payload = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VersionRegistryError(f"version registry cannot be read: {candidate}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        raise VersionRegistryError("version registry has an invalid shape")
    supplied = str(payload.get("registry_signature") or "")
    unsigned = {key: value for key, value in payload.items() if key != "registry_signature"}
    if not supplied or supplied != _payload_hash(unsigned):
        raise VersionRegistryError("version registry signature mismatch")
    return payload


def build_run_manifest(
    run_id: str,
    dependency_ids: Iterable[str],
    *,
    registry: Mapping[str, object] | None = None,
    root: Path | None = None,
    code_revision: str | None = None,
    settings_identity: Mapping[str, object] | None = None,
    dataset_bindings: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Resolve exact version/hash references for one immutable run.

    ``dataset_bindings`` pins the exact data state (for example the adjusted-price snapshot
    checksum) the run was built from; it is recorded only when supplied.
    """

    if not _SAFE_ID_RE.fullmatch(str(run_id).strip()):
        raise VersionRegistryError("run_id must be a safe local identifier")
    current = dict(registry) if registry is not None else build_version_registry(root, code_revision=code_revision)
    records = {
        str(item.get("artifact_id")): item
        for item in current.get("records", [])
        if isinstance(item, dict) and item.get("artifact_id")
    }
    dependencies: list[dict[str, object]] = []
    for artifact_id in sorted(set(str(item) for item in dependency_ids)):
        record = records.get(artifact_id)
        if record is None:
            raise VersionRegistryError(f"run dependency is not registered: {artifact_id}")
        if not bool(record.get("available")):
            raise VersionRegistryError(f"run dependency is unavailable: {artifact_id}")
        dependencies.append(
            {
                "artifact_id": artifact_id,
                "kind": record.get("kind"),
                "version": record.get("version"),
                "content_hash": record.get("content_hash"),
                "registry_signature": current.get("registry_signature"),
            }
        )
    resolved_settings = _resolved_settings_identity(root, settings_identity)
    payload: dict[str, object] = {
        "schema_version": "1.1",
        "manifest_version": "1.1.0",
        "run_id": str(run_id),
        "repository_revision": current.get("repository_revision", "unknown"),
        "registry_signature": current.get("registry_signature"),
        "dependencies": dependencies,
        "settings": resolved_settings,
        "immutable_after_run": True,
        "execution_allowed": False,
    }
    if dataset_bindings:
        payload["dataset_bindings"] = _canonical_bindings(dataset_bindings)
    payload["dependency_graph_hash"] = _payload_hash(dependencies)
    return sign_run_manifest(payload)


def write_run_manifest(
    run_id: str,
    dependency_ids: Iterable[str],
    *,
    registry: Mapping[str, object] | None = None,
    root: Path | None = None,
    code_revision: str | None = None,
    settings_identity: Mapping[str, object] | None = None,
    dataset_bindings: Mapping[str, object] | None = None,
) -> Path:
    root = Path(root) if root is not None else ROOT
    payload = build_run_manifest(
        run_id,
        dependency_ids,
        registry=registry,
        root=root,
        code_revision=code_revision,
        settings_identity=settings_identity,
        dataset_bindings=dataset_bindings,
    )
    destination = root / "data" / "derived" / "run_manifests" / f"{run_id}.json"
    if destination.exists():
        existing = json.loads(destination.read_text(encoding="utf-8"))
        if existing != payload:
            raise VersionRegistryError(f"immutable run manifest already exists with different content: {run_id}")
        return destination
    atomic_write_json(destination, payload)
    return destination


def ensure_run_manifest(
    run_id: str,
    dependency_ids: Iterable[str],
    *,
    registry: Mapping[str, object] | None = None,
    root: Path | None = None,
    code_revision: str | None = None,
    settings_identity: Mapping[str, object] | None = None,
    dataset_bindings: Mapping[str, object] | None = None,
) -> Path:
    """Return an existing immutable manifest or create it once.

    An existing manifest is reused only when its settings, dependencies and dataset bindings
    all equal the requested ones; any difference is a hard error, never an overwrite.
    """

    root = Path(root) if root is not None else ROOT
    destination = root / "data" / "derived" / "run_manifests" / f"{run_id}.json"
    if destination.is_file():
        existing = json.loads(destination.read_text(encoding="utf-8"))
        if not isinstance(existing, dict) or not existing.get("manifest_signature"):
            raise VersionRegistryError(f"run manifest is invalid: {destination}")
        if not verify_run_manifest_signature(existing):
            raise VersionRegistryError(f"run manifest signature mismatch: {destination}")
        # Schema-1.0 manifests are immutable historical evidence created
        # before settings identity became part of the run contract.  Preserve
        # them byte-for-byte; every newly created schema-1.1 manifest below is
        # settings-aware and is compared strictly.
        if existing.get("schema_version") == "1.0" and "settings" not in existing:
            return destination
        expected_settings = _resolved_settings_identity(root, settings_identity)
        if existing.get("settings") != expected_settings:
            raise VersionRegistryError(
                f"immutable run manifest already exists with different settings: {run_id}"
            )
        existing_ids = {
            str(item.get("artifact_id"))
            for item in existing.get("dependencies", [])
            if isinstance(item, dict) and item.get("artifact_id")
        }
        expected_ids = {str(item) for item in dependency_ids}
        if existing_ids != expected_ids:
            raise VersionRegistryError(
                f"immutable run manifest already exists with different dependencies: {run_id}"
            )
        if _canonical_bindings(existing.get("dataset_bindings")) != _canonical_bindings(dataset_bindings):
            raise VersionRegistryError(
                f"immutable run manifest already exists with different dataset bindings: {run_id}"
            )
        return destination
    return write_run_manifest(
        run_id,
        dependency_ids,
        registry=registry,
        root=root,
        code_revision=code_revision,
        settings_identity=settings_identity,
        dataset_bindings=dataset_bindings,
    )


def settings_bound_run_id(
    base_run_id: str,
    *,
    root: Path | None = None,
    settings_identity: Mapping[str, object] | None = None,
) -> str:
    """Bind a mutable run label to the exact effective settings revision."""

    base = str(base_run_id).strip()
    if not _SAFE_ID_RE.fullmatch(base):
        raise VersionRegistryError("base_run_id must be a safe local identifier")
    identity = _resolved_settings_identity(root, settings_identity)
    revision = str(identity.get("settings_revision") or "").casefold()
    if re.fullmatch(r"[0-9a-f]{64}", revision) is None:
        raise VersionRegistryError("settings revision must be a SHA-256 digest")
    suffix = f"__s{revision[:12]}"
    candidate = f"{base[: 128 - len(suffix)]}{suffix}"
    if not _SAFE_ID_RE.fullmatch(candidate):
        raise VersionRegistryError("settings-bound run_id is invalid")
    return candidate


def price_bound_run_label(
    base_run_id: str,
    price_binding: Mapping[str, object],
    fx_binding: Mapping[str, object] | None = None,
) -> str:
    """Bind a run label to the exact adjusted-price snapshot (and FX series) it is built from.

    The result still goes through ``settings_bound_run_id``, so one run identity covers the
    label, the price state, the FX series behind an EUR currency basis and the settings revision.
    An ``fx_binding`` whose checksum is not a SHA-256 digest (``not_required``: an all-EUR
    universe) adds nothing, so EUR-only run identities are unchanged.
    """

    checksum = str(price_binding.get("price_snapshot_checksum") or "").casefold()
    if re.fullmatch(r"[0-9a-f]{64}", checksum) is None:
        raise VersionRegistryError("price snapshot checksum must be a SHA-256 digest")
    suffix = f"_p{checksum[:12]}"
    fx_checksum = str((fx_binding or {}).get("fx_snapshot_checksum") or "").casefold()
    if re.fullmatch(r"[0-9a-f]{64}", fx_checksum) is not None:
        suffix += f"_x{fx_checksum[:12]}"
    # Leave room for the "__s" + 12-hex settings suffix added by settings_bound_run_id.
    return f"{str(base_run_id).strip()[: 128 - 15 - len(suffix)]}{suffix}"


def _canonical_bindings(value: object) -> dict[str, object]:
    """Round-trip bindings through canonical JSON so equality ignores key order and tuple/list."""

    if not value:
        return {}
    if not isinstance(value, Mapping):
        raise VersionRegistryError("dataset bindings must be a mapping")
    return json.loads(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str))


def current_settings_revision(root: Path | None = None) -> str:
    """Return the canonical settings revision used by cache metadata."""

    revision = str(current_settings_identity(root).get("settings_revision") or "").casefold()
    if re.fullmatch(r"[0-9a-f]{64}", revision) is None:
        raise VersionRegistryError("settings revision must be a SHA-256 digest")
    return revision


def current_settings_identity(root: Path | None = None) -> dict[str, object]:
    """Capture one settings identity for a complete run/publication boundary."""

    return _resolved_settings_identity(root, None)


def cache_invalidation(
    previous_manifest: Mapping[str, object],
    current_registry: Mapping[str, object],
) -> dict[str, object]:
    """Explain whether cached output can be reused under a new registry."""

    current_records = {
        str(item.get("artifact_id")): item
        for item in current_registry.get("records", [])
        if isinstance(item, dict) and item.get("artifact_id")
    }
    changed: list[dict[str, object]] = []
    for dependency in previous_manifest.get("dependencies", []):
        if not isinstance(dependency, dict):
            continue
        artifact_id = str(dependency.get("artifact_id") or "")
        current = current_records.get(artifact_id)
        reason = None
        if current is None or not bool(current.get("available")):
            reason = "dependency_unavailable"
        elif dependency.get("version") != current.get("version"):
            reason = "semantic_version_changed"
        elif dependency.get("content_hash") != current.get("content_hash"):
            reason = "content_hash_changed"
        if reason:
            changed.append({"artifact_id": artifact_id, "reason": reason})
    changed.sort(key=lambda item: str(item["artifact_id"]))
    return {
        "cache_reusable": not changed,
        "requires_rebuild": bool(changed),
        "changed_dependencies": changed,
        "current_registry_signature": current_registry.get("registry_signature"),
        "execution_allowed": False,
    }


def migration_plan(from_version: str, to_version: str) -> dict[str, object]:
    """Return an explicit forward-only migration decision for registry data."""

    source = parse_semver(from_version)
    target = parse_semver(to_version)
    if source > target:
        raise VersionRegistryError(f"backward registry migration is not supported: {from_version} -> {to_version}")
    return {
        "from_version": from_version,
        "to_version": to_version,
        "forward_only": True,
        "status": "current" if source == target else "migration_required",
        "requires_rebuild": source != target,
        "steps": [] if source == target else [f"migrate:{from_version}:{to_version}"],
    }


def compatibility_summary(registry: Mapping[str, object]) -> dict[str, object]:
    records = [item for item in registry.get("records", []) if isinstance(item, dict)]
    return {
        "registry_version": registry.get("registry_version", "unavailable"),
        "registry_signature": registry.get("registry_signature", "unavailable"),
        "record_count": len(records),
        "available_count": sum(bool(item.get("available")) for item in records),
        "unavailable_count": sum(not bool(item.get("available")) for item in records),
        "deprecated_count": sum(bool(item.get("deprecated")) for item in records),
        "rebuild_sensitive_count": sum(bool(item.get("requires_rebuild")) for item in records),
        "forward_only_migrations": True,
        "immutable_after_run": bool(registry.get("immutable_after_run")),
    }


def _build_records(root: Path) -> tuple[VersionRecord, ...]:
    specs = (
        ("schema:local-storage", "schema", "4.0.0", "configs/storage_policy.yaml", (), "storage_schema_version"),
        ("formula:score-engine-v3", "formula", "3.4.0", "configs/score_engine_v3.yaml", ("schema:local-storage",), "formula_version"),
        ("feature:feature-registry", "feature", "1.0.0", "configs/feature_registry.yaml", ("schema:local-storage",), "policy_version"),
        ("policy:gate-policy", "policy", "1.0.0", "configs/gate_policy.yaml", ("schema:local-storage",), "policy_version"),
        ("policy:product-governance", "policy", "1.0.0", "configs/product_governance.yaml", (), "policy_version"),
        ("policy:audit-manifest", "policy", "1.0.0", "configs/audit_manifest.yaml", (), "version"),
        ("policy:portfolio-targets", "policy", "1.0.0", "configs/portfolio_targets.yaml", ("dataset:universe",), "schema_version"),
        ("policy:risk-limits", "policy", "1.0.0", "configs/risk_limits.yaml", ("policy:portfolio-targets",), "schema_version"),
        ("policy:costs", "policy", "1.0.0", "configs/costs.yaml", ("policy:portfolio-targets",), "schema_version"),
        ("policy:model-settings", "policy", "1.0.0", "configs/model_settings.yaml", ("formula:score-engine-v3",), "schema_version"),
        ("policy:strategy-scope", "policy", "2.0.0", "configs/strategy_scope.yaml", ("policy:gate-policy",), "schema_version"),
        ("policy:settings-bundle", "policy", "1.0.0", "configs/settings.yaml", ("policy:strategy-scope",), "semantic_version"),
        ("dataset:universe", "dataset", "1.0.0", "configs/universe.yaml", ("schema:local-storage",), "schema_version"),
        ("dataset:prices", "dataset", "1.0.0", "data/validated/prices/prices_daily.parquet", ("schema:local-storage",), None),
        ("dataset:features", "dataset", "1.0.0", "data/features/features_daily.parquet", ("dataset:prices",), None),
        ("dataset:forecasts", "dataset", "1.0.0", "data/forecasts", ("dataset:features",), None),
        ("dataset:score-history", "dataset", "1.0.0", "data/derived/score_history.parquet", ("schema:local-storage",), None),
        ("model:baseline", "model", "1.0.0", "configs/model_settings.yaml", ("formula:score-engine-v3",), "schema_version"),
        ("model:timesfm", "model", "1.0.0", "configs/model_settings.yaml", ("formula:score-engine-v3",), "schema_version"),
        ("model:toto", "model", "1.0.0", "configs/model_settings.yaml", ("formula:score-engine-v3",), "schema_version"),
        ("code:etf-cockpit", "code", "1.0.0", "src/etf_cockpit", (), None),
    )
    records: list[VersionRecord] = []
    for artifact_id, kind, version, relative_source, dependencies, metadata_key in specs:
        source_path = root / relative_source
        store_digest = None
        manifest = source_path.with_suffix("") / "manifest.json"  # the month store (duckdb_store.price_manifest_path)
        if artifact_id == "dataset:prices" and manifest.is_file():  # its digest; reading the parts' bytes is never needed
            wait_for_atomic_group(manifest)  # as duckdb_store.price_store_digest, which core must not import
            store_digest = str(json.loads(manifest.read_bytes())["digest"])
        available = store_digest is not None or source_path.exists()
        content_hash = store_digest or (_hash_path(source_path) if available else "")
        metadata: dict[str, object] = {"source_version": _read_source_version(source_path, metadata_key)}
        if kind == "model":
            metadata["optional"] = artifact_id != "model:baseline"
        records.append(
            VersionRecord(
                artifact_id=artifact_id,
                kind=kind,
                version=version,
                content_hash=content_hash,
                source=relative_source,
                available=available,
                dependencies=tuple(dependencies),
                compatibility="compatible" if available else "unavailable_optional" if kind == "model" else "unavailable",
                requires_rebuild=kind not in {"code"},
                metadata=metadata,
            )
        )
    return tuple(records)


# Per-process memo: resolved source path -> (stat listing, digest). A source whose
# files were all stat-unchanged since the last hash is not read again.
_HASH_MEMO: dict[Path, tuple[tuple[tuple[str, int, int], ...], str]] = {}
_RACY_NS = 2_000_000_000


def _hash_path(path: Path) -> str:
    is_file = path.is_file()
    if is_file:
        files = [(path, path.stat())]
    else:
        files = []
        for item in path.rglob("*"):
            if "__pycache__" in item.parts or item.suffix == ".pyc":
                continue
            try:
                item_stat = item.stat()
            except OSError:
                continue
            if stat.S_ISREG(item_stat.st_mode):
                files.append((item, item_stat))
        files.sort()
    listing = tuple(
        (item.relative_to(path).as_posix(), item_stat.st_size, item_stat.st_mtime_ns) for item, item_stat in files
    )
    key = path.resolve()
    cached = _HASH_MEMO.get(key)
    if cached is not None and cached[0] == listing:
        return cached[1]
    digest = hashlib.sha256()
    if is_file:
        digest.update(_hash_bytes(path))
    else:
        for item, _ in files:
            digest.update(item.relative_to(path).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(_hash_bytes(item))
            digest.update(b"\0")
    content_hash = digest.hexdigest()
    hashed_ns = time.time_ns()
    if all(abs(hashed_ns - mtime_ns) >= _RACY_NS for _, _, mtime_ns in listing):
        _HASH_MEMO[key] = (listing, content_hash)
    else:
        _HASH_MEMO.pop(key, None)
    return content_hash


_TEXT_HASH_SUFFIXES = {".csv", ".json", ".md", ".py", ".txt", ".yaml", ".yml"}


def _hash_bytes(path: Path) -> bytes:
    """Normalise text line endings without altering binary artefact hashes."""

    data = path.read_bytes()
    return data.replace(b"\r\n", b"\n") if path.suffix.casefold() in _TEXT_HASH_SUFFIXES else data


def _read_source_version(path: Path, key: str | None) -> str:
    if not key or not path.is_file():
        return "unavailable"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().startswith(f"{key}:"):
            return line.split(":", 1)[1].strip().strip('"\'')
    return "unavailable"


def _payload_hash(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def sign_run_manifest(payload: Mapping[str, object]) -> dict[str, object]:
    """Return a manifest with the existing canonical content signature."""

    unsigned = {key: value for key, value in payload.items() if key != "manifest_signature"}
    return {**unsigned, "manifest_signature": _payload_hash(unsigned)}


def verify_run_manifest_signature(payload: Mapping[str, object]) -> bool:
    """Verify a run manifest signature without trusting any payload fields."""

    if not isinstance(payload, Mapping):
        return False
    supplied = str(payload.get("manifest_signature") or "")
    if not supplied:
        return False
    unsigned = {key: value for key, value in payload.items() if key != "manifest_signature"}
    return supplied == _payload_hash(unsigned)


def _resolved_settings_identity(
    root: Path | None,
    supplied: Mapping[str, object] | None,
) -> dict[str, object]:
    if supplied is not None:
        identity = dict(supplied)
    else:
        from etf_cockpit.core.settings_bundle import load_settings_bundle, settings_run_identity

        resolved_root = Path(root) if root is not None else ROOT
        identity = settings_run_identity(load_settings_bundle(resolved_root))
    if bool(identity.get("execution_allowed")):
        raise VersionRegistryError("settings identity cannot enable execution")
    required = {"settings_schema_version", "settings_version", "settings_revision", "settings_snapshot_id"}
    if not required <= set(identity):
        raise VersionRegistryError("settings identity is incomplete")
    identity["execution_allowed"] = False
    return identity


__all__ = [
    "REGISTRY_SCHEMA_VERSION",
    "REGISTRY_VERSION",
    "RUN_MANIFEST_DIR",
    "VERSION_REGISTRY_PATH",
    "VersionRecord",
    "VersionRegistryError",
    "build_run_manifest",
    "sign_run_manifest",
    "verify_run_manifest_signature",
    "build_version_registry",
    "cache_invalidation",
    "compatibility_summary",
    "current_settings_identity",
    "current_settings_revision",
    "ensure_run_manifest",
    "price_bound_run_label",
    "load_version_registry",
    "migration_plan",
    "parse_semver",
    "settings_bound_run_id",
    "write_run_manifest",
    "write_version_registry",
]

"""Catalog-backed GGUF model assets, verification, and readiness checks."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agronomy_agent.inference.binary_installer import (
    DEFAULT_MODEL_CATALOG,
    DEFAULT_RELEASES_MANIFEST,
    find_catalog_model,
    models_dir,
    resolve_llama_server_binary,
    resolve_local_gguf,
    sha256_file_verified,
)
from agronomy_agent.inference.llama_server_manager import resolve_external_llm_base_url
from agronomy_agent.inference.protocol import LlamaServerModelSpec
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable


@dataclass(frozen=True)
class ModelAsset:
    """Pinned local model file identity backed by ``configs/model_catalog.json``."""

    name: str
    size: int
    sha256: str
    blob_id: str


def pinned_model_assets(
    model_id: str,
    revision: str | None = None,
    *,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
    include_mmproj: bool = False,
    include_mtp_draft: bool = False,
) -> tuple[ModelAsset, ...]:
    """Return pinned GGUF asset descriptors for a catalog model."""

    spec = find_catalog_model(model_id, catalog_path=catalog_path)
    if spec is None:
        return ()
    if revision is not None and str(revision).strip() and str(revision).strip() != spec.revision:
        return ()
    assets = [
        ModelAsset(
            name=spec.filename,
            size=spec.bytes,
            sha256=spec.sha256,
            blob_id=spec.sha256,
        )
    ]
    if include_mmproj and spec.mmproj is not None:
        assets.append(
            ModelAsset(
                name=spec.mmproj.filename,
                size=spec.mmproj.bytes,
                sha256=spec.mmproj.sha256,
                blob_id=spec.mmproj.sha256,
            )
        )
    if include_mtp_draft and spec.mtp_draft is not None:
        assets.append(
            ModelAsset(
                name=spec.mtp_draft.filename,
                size=spec.mtp_draft.bytes,
                sha256=spec.mtp_draft.sha256,
                blob_id=spec.mtp_draft.sha256,
            )
        )
    return tuple(assets)


def verified_model_asset(path: Path, root: Path, asset: ModelAsset) -> bool:
    """Verify a local file stays inside ``root`` and matches exact size and SHA-256."""

    try:
        resolved_root = root.resolve(strict=True)
        target = path.resolve(strict=True)
        if not target.is_relative_to(resolved_root) or not target.is_file():
            return False
        if target.stat().st_size != asset.size:
            return False
        return sha256_file_verified(target) == asset.sha256
    except (OSError, RuntimeError):
        return False


def resolve_catalog_or_dropin_model(
    model_id: str,
    *,
    revision: str | None = None,
    app_data_dir: str | Path | None = None,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
    require_mmproj: bool = False,
    use_mtp_draft: bool = True,
    require_mtp_draft: bool = False,
    mtp_draft_n_max: int | None = None,
) -> LlamaServerModelSpec:
    """Resolve and SHA-256 verify a catalog model, ``local:<stem>`` drop-in, or GGUF path."""

    raw = str(model_id or "").strip()
    if not raw:
        raise LocalModelSnapshotUnavailable("Model identifier or GGUF path must be non-empty.")

    if raw.startswith("local:"):
        stem = raw[len("local:") :].strip()
        if not stem:
            raise LocalModelSnapshotUnavailable("Drop-in GGUF model identifier must be non-empty.")
        candidate = models_dir(app_data_dir) / (stem if stem.endswith(".gguf") else f"{stem}.gguf")
        spec = resolve_local_gguf(
            candidate,
            app_data_dir=app_data_dir,
            catalog_path=catalog_path,
            require_mmproj=require_mmproj,
            use_mtp_draft=use_mtp_draft,
            require_mtp_draft=require_mtp_draft,
            mtp_draft_n_max=mtp_draft_n_max,
        )
        return LlamaServerModelSpec(
            model_id=raw,
            gguf_path=spec.gguf_path,
            expected_sha256=spec.expected_sha256,
            expected_bytes=spec.expected_bytes,
            model_revision=spec.model_revision,
            family=spec.family,
            mmproj_path=spec.mmproj_path,
            mmproj_expected_sha256=spec.mmproj_expected_sha256,
            mmproj_expected_bytes=spec.mmproj_expected_bytes,
            mtp_draft_path=spec.mtp_draft_path,
            mtp_draft_expected_sha256=spec.mtp_draft_expected_sha256,
            mtp_draft_expected_bytes=spec.mtp_draft_expected_bytes,
            mtp_draft_n_max=spec.mtp_draft_n_max,
            context_size=spec.context_size,
            kv_cache_type=spec.kv_cache_type,
            flash_attention=spec.flash_attention,
            reasoning_budget=spec.reasoning_budget,
            reasoning_format=spec.reasoning_format,
        )

    catalog_spec = find_catalog_model(raw, catalog_path=catalog_path)
    if catalog_spec is not None and revision is not None:
        cleaned_rev = str(revision).strip()
        if cleaned_rev and cleaned_rev != catalog_spec.revision:
            raise LocalModelSnapshotUnavailable(
                f"Configured revision {cleaned_rev} does not match pinned catalog revision "
                f"{catalog_spec.revision} for {catalog_spec.model_id}."
            )

    return resolve_local_gguf(
        raw,
        app_data_dir=app_data_dir,
        catalog_path=catalog_path,
        require_mmproj=require_mmproj,
        use_mtp_draft=use_mtp_draft,
        require_mtp_draft=require_mtp_draft,
        mtp_draft_n_max=mtp_draft_n_max,
    )


def local_model_readiness(
    model_id: str,
    *,
    revision: str | None = None,
    app_data_dir: str | Path | None = None,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
    releases_manifest_path: str | Path = DEFAULT_RELEASES_MANIFEST,
    require_binary: bool = True,
) -> dict[str, Any]:
    """Return local readiness for a GGUF model and managed ``llama-server`` runtime."""

    external_url = resolve_external_llm_base_url()
    if external_url:
        return {
            "ready": True,
            "status": "external_override",
            "model_id": model_id,
            "revision": revision,
            "endpoint": external_url,
            "detail": f"Using external OpenAI-compatible inference endpoint ({external_url}).",
        }

    try:
        spec = resolve_catalog_or_dropin_model(
            model_id,
            revision=revision,
            app_data_dir=app_data_dir,
            catalog_path=catalog_path,
        )
    except (LocalModelSnapshotUnavailable, RuntimeError, ValueError) as exc:
        return {
            "ready": False,
            "status": "not_installed",
            "model_id": model_id,
            "revision": revision,
            "detail": str(exc),
        }

    binary_info: dict[str, Any] = {}
    if require_binary:
        try:
            binary = resolve_llama_server_binary(
                app_data_dir=app_data_dir,
                manifest_path=releases_manifest_path,
            )
            binary_info = {
                "binary_path": str(binary.path),
                "binary_sha256": binary.sha256,
                "release_tag": binary.release_tag,
                "gpu_backend": binary.gpu_backend,
            }
        except (LocalModelSnapshotUnavailable, RuntimeError, ValueError) as exc:
            return {
                "ready": False,
                "status": "not_installed",
                "model_id": model_id,
                "revision": spec.model_revision or revision,
                "snapshot": str(spec.gguf_path),
                "gguf_path": str(spec.gguf_path),
                "gguf_sha256": spec.expected_sha256,
                "detail": str(exc),
            }

    return {
        "ready": True,
        "status": "ready",
        "model_id": model_id,
        "revision": spec.model_revision or revision,
        "snapshot": str(spec.gguf_path),
        "gguf_path": str(spec.gguf_path),
        "gguf_sha256": spec.expected_sha256,
        **binary_info,
        "detail": "Verified GGUF model and llama-server runtime are available locally.",
    }

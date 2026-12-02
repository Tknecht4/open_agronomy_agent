"""Explicit, local-only installation of verified llama-server binaries and catalog GGUF models."""
from __future__ import annotations

from contextlib import contextmanager
import logging
import os
from pathlib import Path
import shutil
from threading import Lock
from typing import Iterator

from agronomy_agent.inference.binary_installer import (
    DEFAULT_MODEL_CATALOG,
    DEFAULT_RELEASES_MANIFEST,
    catalog_model_local_path,
    default_app_data_dir,
    detect_platform_key,
    download_catalog_model,
    find_catalog_model,
    install_llama_server_binary,
    load_releases_manifest,
    models_dir,
    resolve_llama_server_binary,
    verify_gguf_file,
)
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable

_LOG = logging.getLogger(__name__)
_DOWNLOAD_RESERVE = 128 * 1024**2


class ModelInstallError(RuntimeError):
    """An installation failure whose message can be shown to the operator."""


class ModelInstallation:
    def __init__(self, *, app_data_dir: str | Path | None = None) -> None:
        self._lock = Lock()
        self._active: str | None = None
        self._failures: dict[str, str] = {}
        self._app_data_dir = Path(app_data_dir).expanduser().resolve() if app_data_dir is not None else None

    def status(self, model_id: str) -> tuple[str | None, str | None]:
        with self._lock:
            if self._active == model_id:
                return "downloading", None
            failure = self._failures.get(model_id)
            return ("failed", failure) if failure else (None, None)

    def start(self, model_id: str) -> bool:
        with self._lock:
            if self._active == model_id:
                return False
            if self._active is not None:
                raise ModelInstallError("Wait for the current model download to finish.")
            self._failures.pop(model_id, None)
            self._active = model_id
            return True

    def run(self, model_id: str, revision: str | None = None) -> None:
        failure = None
        try:
            install_model(
                model_id,
                revision,
                app_data_dir=self._app_data_dir,
            )
        except ModelInstallError as error:
            failure = str(error)
        except Exception as error:
            _LOG.warning("Local model installation failed for %s: %s", model_id, type(error).__name__)
            failure = "Could not download and verify the model. Check your connection and try again."
        finally:
            with self._lock:
                if failure:
                    self._failures[model_id] = failure
                self._active = None


@contextmanager
def _lock_install_dir(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".open-agronomy-install.lock"
    if os.name != "nt":
        import fcntl

        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, "r+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ModelInstallError(
                    "Another model download is using this storage directory. Try again shortly."
                ) from None
            yield
    else:
        yield


def _required_download_bytes(
    model_id: str,
    *,
    app_data_dir: Path,
    catalog_path: str | Path,
    releases_manifest_path: str | Path,
    include_mmproj: bool,
    include_mtp_draft: bool = True,
) -> int:
    spec = find_catalog_model(model_id, catalog_path=catalog_path)
    if spec is None:
        return 0
    required = 0
    try:
        verify_gguf_file(
            catalog_model_local_path(spec, app_data_dir=app_data_dir),
            expected_sha256=spec.sha256,
            expected_bytes=spec.bytes,
        )
    except LocalModelSnapshotUnavailable:
        required += spec.bytes
    if include_mmproj and spec.mmproj is not None:
        mmproj_path = models_dir(app_data_dir) / spec.model_id / spec.mmproj.filename
        try:
            verify_gguf_file(
                mmproj_path,
                expected_sha256=spec.mmproj.sha256,
                expected_bytes=spec.mmproj.bytes,
            )
        except LocalModelSnapshotUnavailable:
            required += spec.mmproj.bytes
    if include_mtp_draft and spec.mtp_draft is not None:
        mtp_path = models_dir(app_data_dir) / spec.model_id / spec.mtp_draft.filename
        try:
            verify_gguf_file(
                mtp_path,
                expected_sha256=spec.mtp_draft.sha256,
                expected_bytes=spec.mtp_draft.bytes,
            )
        except LocalModelSnapshotUnavailable:
            required += spec.mtp_draft.bytes
    try:
        resolve_llama_server_binary(
            app_data_dir=app_data_dir,
            manifest_path=releases_manifest_path,
        )
    except LocalModelSnapshotUnavailable:
        try:
            _, platforms = load_releases_manifest(releases_manifest_path)
            asset = platforms.get(detect_platform_key())
            if asset is not None:
                required += asset.bytes + sum(comp.bytes for comp in asset.companion_archives)
        except (RuntimeError, ValueError, OSError):
            pass
    return required


def install_model(
    model_id: str,
    revision: str | None = None,
    *,
    app_data_dir: str | Path | None = None,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
    releases_manifest_path: str | Path = DEFAULT_RELEASES_MANIFEST,
    include_mmproj: bool = False,
    include_mtp_draft: bool = True,
) -> None:
    """Download and SHA-256 verify both pinned ``llama-server`` and the target catalog GGUF."""

    spec = find_catalog_model(model_id, catalog_path=catalog_path)
    if spec is None:
        raise ModelInstallError("This model is unavailable for download.")
    if revision is not None and str(revision).strip() and str(revision).strip() != spec.revision:
        raise ModelInstallError("The requested model revision does not match the verified catalog.")
    if spec.gated:
        raise ModelInstallError("This model requires external authorization and cannot be downloaded anonymously.")

    target_app_data = default_app_data_dir(app_data_dir)
    target_models_dir = models_dir(target_app_data)
    target_models_dir.mkdir(parents=True, exist_ok=True)

    with _lock_install_dir(target_models_dir):
        required = _required_download_bytes(
            spec.model_id,
            app_data_dir=target_app_data,
            catalog_path=catalog_path,
            releases_manifest_path=releases_manifest_path,
            include_mmproj=include_mmproj,
            include_mtp_draft=include_mtp_draft,
        )
        if required and shutil.disk_usage(target_models_dir).free < required + _DOWNLOAD_RESERVE:
            needed_gb = (required + _DOWNLOAD_RESERVE) / 10**9
            raise ModelInstallError(f"Free at least {needed_gb:.1f} GB in local model storage and try again.")

        try:
            install_llama_server_binary(
                app_data_dir=target_app_data,
                manifest_path=releases_manifest_path,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            raise ModelInstallError(
                f"Could not install the verified llama-server runtime: {exc}"
            ) from exc

        try:
            download_catalog_model(
                spec.model_id,
                app_data_dir=target_app_data,
                catalog_path=catalog_path,
                include_mmproj=include_mmproj,
                include_mtp_draft=include_mtp_draft,
            )
        except (LocalModelSnapshotUnavailable, ValueError, RuntimeError, OSError) as exc:
            raise ModelInstallError(
                f"The downloaded model did not match the verified files: {exc}"
            ) from exc

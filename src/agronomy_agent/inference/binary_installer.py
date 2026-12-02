"""Pinned llama-server binary and GGUF model verification/installation helpers."""

from __future__ import annotations

import ctypes.util
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import Any, Callable
import zipfile

import httpx

from agronomy_agent.inference.protocol import (
    CatalogModelSpec,
    DropInModelSpec,
    LlamaServerModelSpec,
    MmprojSpec,
    MtpDraftSpec,
)
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable
from agronomy_agent.paths import repo_path


RELEASES_MANIFEST_SCHEMA = "open_agronomy_agent.llama_server_releases.v1"
MODEL_CATALOG_SCHEMA = "open_agronomy_agent.model_catalog.v1"
INSTALL_RECEIPT_SCHEMA = "open_agronomy_agent.llama_server_install_receipt.v1"
INSTALL_RECEIPT_FILENAME = ".install_receipt.json"

DEFAULT_RELEASES_MANIFEST = "configs/llama_server_releases.json"
DEFAULT_MODEL_CATALOG = "configs/model_catalog.json"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_VERSIONED_SO_RE = re.compile(r"\.so\.[0-9][0-9A-Za-z._-]*$", re.IGNORECASE)


@dataclass(frozen=True)
class CompanionArchiveSpec:
    """Companion runtime archive (e.g., CUDA runtime DLLs/SOs) for a release asset."""

    asset_name: str
    archive_format: str
    bytes: int
    sha256: str
    url: str


@dataclass(frozen=True)
class PlatformReleaseAsset:
    """Pinned llama-server release archive specification for one host platform."""

    platform_key: str
    release_tag: str
    asset_name: str
    archive_format: str
    binary_name: str
    gpu_backend: str
    default_n_gpu_layers: int
    bytes: int
    sha256: str
    url: str
    companion_archives: tuple[CompanionArchiveSpec, ...] = ()


@dataclass(frozen=True)
class VerifiedBinary:
    """Verified local llama-server executable identity."""

    path: Path
    sha256: str
    release_tag: str
    platform_key: str
    gpu_backend: str
    default_n_gpu_layers: int
    source: str = "managed_release"


def default_app_data_dir(explicit: str | Path | None = None) -> Path:
    """Resolve the managed app-data directory outside any Git checkout."""

    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    env_override = os.getenv("AGRONOMY_AGENT_APP_DATA_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    # Lazy import avoids any circular import with server.settings -> agent.
    from agronomy_agent.server.settings import platform_app_data_dir

    return platform_app_data_dir().expanduser().resolve()


def _validate_sha256(value: Any, *, field_name: str) -> str:
    text = str(value or "").strip().lower()
    if not _SHA256_RE.fullmatch(text):
        raise ValueError(f"{field_name} must be a 64-character lowercase SHA-256 hex digest")
    return text


def _validate_filename(value: Any, *, field_name: str) -> str:
    text = str(value or "").strip()
    if not text or text in {".", ".."} or not _SAFE_FILENAME_RE.fullmatch(text):
        raise ValueError(f"{field_name} contains an unsafe filename: {value!r}")
    return text


def _validate_positive_int(value: Any, *, field_name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


@lru_cache(maxsize=256)
def _cached_file_sha256(path_str: str, identity: tuple[int, int, int, int, int]) -> str:
    """Hash a file keyed by stat identity so any mutation triggers re-verification."""

    target = Path(path_str)
    with target.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    st = target.stat()
    if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != identity:
        raise OSError(f"file changed while verifying SHA-256: {target}")
    return digest


def sha256_file_verified(path: str | Path) -> str:
    """Compute (or return stat-validated cached) SHA-256 hex digest of a regular file."""

    target = Path(path).resolve(strict=True)
    if not target.is_file():
        raise OSError(f"not a regular file: {target}")
    st = target.stat()
    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    return _cached_file_sha256(str(target), identity)


def has_nvidia_gpu(
    *,
    system: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    find_library_fn: Callable[[str], str | None] = ctypes.util.find_library,
) -> bool:
    """Best-effort detection of an NVIDIA CUDA-capable GPU on Windows or Linux."""

    host_system = (system or platform.system()).strip().lower()
    if host_system == "darwin":
        return False

    if host_system == "windows":
        system_root = os.environ.get("SystemRoot") or r"C:\Windows"
        nvcuda = Path(system_root) / "System32" / "nvcuda.dll"
        if nvcuda.is_file() or bool(find_library_fn("nvcuda")):
            return True

    if host_system == "linux":
        if Path("/dev/nvidia0").exists() or Path("/dev/nvidiactl").exists():
            return True
        if bool(find_library_fn("cuda")):
            return True

    nvidia_smi = which_fn("nvidia-smi")
    if nvidia_smi:
        try:
            proc = run_fn(
                [nvidia_smi, "-L"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
            if getattr(proc, "returncode", 1) == 0:
                stdout = getattr(proc, "stdout", b"") or b""
                if isinstance(stdout, bytes):
                    stdout = stdout.decode("utf-8", errors="ignore")
                if "GPU" in stdout or not stdout.strip():
                    return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def detect_platform_key(
    *,
    system: str | None = None,
    machine: str | None = None,
    nvidia_gpu: bool | None = None,
) -> str:
    """Detect the pinned llama-server release platform key for the current host."""

    explicit_platform = os.getenv("AGRONOMY_LLAMA_SERVER_PLATFORM", "").strip().lower()
    if explicit_platform and system is None and machine is None and nvidia_gpu is None:
        return explicit_platform

    host_system = (system or platform.system()).strip().lower()
    host_machine = (machine or platform.machine()).strip().lower()

    if host_system == "darwin":
        if host_machine in {"arm64", "aarch64"}:
            return "macos-arm64"
        raise RuntimeError(
            f"Unsupported macOS architecture {host_machine!r}; set AGRONOMY_LLAMA_SERVER_BIN "
            "or AGRONOMY_LLM_BASE_URL for custom builds."
        )

    is_x64 = host_machine in {"x86_64", "amd64", "x64"}
    if host_system == "windows":
        if not is_x64:
            raise RuntimeError(
                f"Unsupported Windows architecture {host_machine!r}; set AGRONOMY_LLAMA_SERVER_BIN "
                "or AGRONOMY_LLM_BASE_URL."
            )
        gpu = has_nvidia_gpu(system="Windows") if nvidia_gpu is None else bool(nvidia_gpu)
        return "win-cuda-x64" if gpu else "win-vulkan-x64"

    if host_system == "linux":
        if not is_x64:
            raise RuntimeError(
                f"Unsupported Linux architecture {host_machine!r}; set AGRONOMY_LLAMA_SERVER_BIN "
                "or AGRONOMY_LLM_BASE_URL."
            )
        gpu = has_nvidia_gpu(system="Linux") if nvidia_gpu is None else bool(nvidia_gpu)
        return "linux-cuda-x64" if gpu else "linux-cpu-x64"

    raise RuntimeError(
        f"Unsupported host platform {host_system!r}/{host_machine!r}; set AGRONOMY_LLAMA_SERVER_BIN "
        "or AGRONOMY_LLM_BASE_URL."
    )


def load_releases_manifest(
    manifest_path: str | Path = DEFAULT_RELEASES_MANIFEST,
) -> tuple[str, dict[str, PlatformReleaseAsset]]:
    """Load and validate ``configs/llama_server_releases.json``."""

    target = Path(manifest_path)
    if not target.is_absolute():
        target = repo_path(target)
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != RELEASES_MANIFEST_SCHEMA:
        raise ValueError(f"Unsupported llama-server releases manifest schema: {target}")
    release_tag = str(payload.get("release_tag") or "").strip()
    if not release_tag or not re.fullmatch(r"[A-Za-z0-9._-]+", release_tag):
        raise ValueError("Releases manifest release_tag is missing or invalid")
    raw_platforms = payload.get("platforms")
    if not isinstance(raw_platforms, dict) or not raw_platforms:
        raise ValueError("Releases manifest must define at least one platform")

    assets: dict[str, PlatformReleaseAsset] = {}
    for platform_key, entry in raw_platforms.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid platform entry for {platform_key!r}")
        companions: list[CompanionArchiveSpec] = []
        for comp in entry.get("companion_archives") or []:
            if not isinstance(comp, dict):
                raise ValueError(f"Invalid companion archive in {platform_key!r}")
            companions.append(
                CompanionArchiveSpec(
                    asset_name=_validate_filename(comp.get("asset_name"), field_name="companion asset_name"),
                    archive_format=str(comp.get("archive_format") or "").strip().lower(),
                    bytes=_validate_positive_int(comp.get("bytes"), field_name="companion bytes"),
                    sha256=_validate_sha256(comp.get("sha256"), field_name="companion sha256"),
                    url=str(comp.get("url") or "").strip(),
                )
            )
            if companions[-1].archive_format not in {"tar.gz", "zip"} or not companions[-1].url.startswith("https://"):
                raise ValueError(f"Invalid companion archive format or URL in {platform_key!r}")
        archive_format = str(entry.get("archive_format") or "").strip().lower()
        url = str(entry.get("url") or "").strip()
        if archive_format not in {"tar.gz", "zip"}:
            raise ValueError(f"Unsupported archive format {archive_format!r} for {platform_key!r}")
        if not url.startswith("https://"):
            raise ValueError(f"Release asset URL must use HTTPS for {platform_key!r}")
        n_gpu_layers = entry.get("default_n_gpu_layers", 0)
        if type(n_gpu_layers) is not int or n_gpu_layers < 0:
            raise ValueError(f"default_n_gpu_layers must be a non-negative integer for {platform_key!r}")
        assets[str(platform_key)] = PlatformReleaseAsset(
            platform_key=str(platform_key),
            release_tag=release_tag,
            asset_name=_validate_filename(entry.get("asset_name"), field_name="asset_name"),
            archive_format=archive_format,
            binary_name=_validate_filename(entry.get("binary_name"), field_name="binary_name"),
            gpu_backend=str(entry.get("gpu_backend") or "cpu").strip().lower(),
            default_n_gpu_layers=n_gpu_layers,
            bytes=_validate_positive_int(entry.get("bytes"), field_name="bytes"),
            sha256=_validate_sha256(entry.get("sha256"), field_name="sha256"),
            url=url,
            companion_archives=tuple(companions),
        )
    return release_tag, assets


def _ensure_within_directory(base_dir: Path, target: Path, *, member_name: str) -> Path:
    resolved_base = base_dir.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError(f"Archive member escapes extraction directory: {member_name!r}")
    return resolved_target


def _validate_archive_member_path(name: str) -> Path:
    normalized = name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Archive member has an absolute or drive-qualified path: {name!r}")
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"Archive member attempts path traversal: {name!r}")
    return Path(*parts)


def safe_extract_zip(archive_path: Path, dest_dir: Path) -> None:
    """Extract a ZIP archive into ``dest_dir`` with strict zip-slip protection."""

    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest_dir.resolve()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f"Refusing symlink inside ZIP archive: {info.filename!r}")
            if info.is_dir():
                rel = _validate_archive_member_path(info.filename)
                target = _ensure_within_directory(resolved_dest, resolved_dest / rel, member_name=info.filename)
                target.mkdir(parents=True, exist_ok=True)
                continue
            rel = _validate_archive_member_path(info.filename)
            target = _ensure_within_directory(resolved_dest, resolved_dest / rel, member_name=info.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            unix_perms = (info.external_attr >> 16) & 0o777
            if os.name != "nt" and unix_perms:
                os.chmod(target, unix_perms)


def safe_extract_tar_gz(archive_path: Path, dest_dir: Path) -> None:
    """Extract a .tar.gz archive into ``dest_dir`` with strict tar-slip protection."""

    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest_dir.resolve()
    with tarfile.open(archive_path, "r:gz") as tf:
        members = tf.getmembers()
        # Extract directories & regular files first, then validated relative symlinks/hardlinks.
        deferred_links: list[tarfile.TarInfo] = []
        for member in members:
            if member.name in {".", "./"}:
                continue
            rel = _validate_archive_member_path(member.name)
            target = _ensure_within_directory(resolved_dest, resolved_dest / rel, member_name=member.name)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isreg():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    raise ValueError(f"Unable to read regular tar member: {member.name!r}")
                with src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                if os.name != "nt":
                    safe_mode = member.mode & 0o777
                    if safe_mode:
                        os.chmod(target, safe_mode)
            elif member.issym() or member.islnk():
                deferred_links.append(member)
            else:
                raise ValueError(f"Refusing special tar member {member.name!r} (type={member.type!r})")

        for member in deferred_links:
            rel = _validate_archive_member_path(member.name)
            target = _ensure_within_directory(resolved_dest, resolved_dest / rel, member_name=member.name)
            linkname = member.linkname
            if not linkname or linkname.startswith("/") or re.match(r"^[A-Za-z]:", linkname):
                raise ValueError(f"Refusing absolute tar link target {linkname!r} for {member.name!r}")
            if member.issym():
                # Validate resolved symlink destination stays strictly inside resolved_dest.
                resolved_link_target = (target.parent / linkname).resolve()
                if not resolved_link_target.is_relative_to(resolved_dest):
                    raise ValueError(
                        f"Refusing symlink escaping extraction directory: {member.name!r} -> {linkname!r}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.symlink(linkname, target)
            elif member.islnk():
                link_rel = _validate_archive_member_path(linkname)
                resolved_link_target = _ensure_within_directory(
                    resolved_dest, resolved_dest / link_rel, member_name=linkname
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.link(resolved_link_target, target)


def _is_shared_library_name(filename: str) -> bool:
    """Return True when ``filename`` is a runtime shared library (.so, .so.*, .dll, .dylib)."""

    lower = filename.strip().lower()
    if not lower:
        return False
    return (
        lower.endswith(".so")
        or lower.endswith(".dll")
        or lower.endswith(".dylib")
        or bool(_VERSIONED_SO_RE.search(lower))
    )


def _extract_companion_shared_libraries(
    archive_path: Path,
    *,
    archive_format: str,
    dest_dir: Path,
    staging_dir: Path,
) -> list[Path]:
    """Safely extract a companion runtime archive and flatten shared libraries into ``dest_dir``.

    Companion archives (e.g., ``cudart-llama-...tar.gz`` / ``.zip``) often wrap their
    shared libraries inside a top-level release subdirectory. Dynamic loaders using
    ``$ORIGIN`` RPATH on Linux or DLL search order on Windows require those libraries
    directly beside ``llama-server[.exe]``.
    """

    staging_dir.mkdir(parents=True, exist_ok=True)
    dest_dir.mkdir(parents=True, exist_ok=True)

    if archive_format == "tar.gz":
        safe_extract_tar_gz(archive_path, staging_dir)
    elif archive_format == "zip":
        safe_extract_zip(archive_path, staging_dir)
    else:
        raise ValueError(f"Unsupported companion archive format: {archive_format!r}")

    resolved_staging = staging_dir.resolve()
    resolved_dest = dest_dir.resolve()

    regular_entries: dict[str, Path] = {}
    symlink_entries: list[tuple[str, str, Path]] = []

    for entry in sorted(staging_dir.rglob("*")):
        name = entry.name
        if not _is_shared_library_name(name):
            continue
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError(f"Companion archive contains unsafe library filename: {name!r}")

        if entry.is_symlink():
            raw_link = os.readlink(entry)
            try:
                resolved_target = entry.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ValueError(
                    f"Companion archive symlink is broken or cyclic: {name!r} -> {raw_link!r}"
                ) from exc
            if not resolved_target.is_relative_to(resolved_staging) or not resolved_target.is_file():
                raise ValueError(
                    f"Companion archive symlink escapes staging directory or is not a file: {name!r} -> {raw_link!r}"
                )
            immediate_name = Path(raw_link).name
            symlink_entries.append((name, immediate_name, resolved_target))
        elif entry.is_file():
            _ensure_within_directory(resolved_staging, entry, member_name=name)
            regular_entries[name] = entry

    placed_names = set(regular_entries) | {name for name, _, _ in symlink_entries}
    placed: list[Path] = []

    for name, src in sorted(regular_entries.items()):
        target = _ensure_within_directory(resolved_dest, resolved_dest / name, member_name=name)
        if target.exists() or target.is_symlink():
            target.unlink()
        shutil.move(str(src), str(target))
        placed.append(target)

    for name, immediate_name, resolved_target in symlink_entries:
        if name in regular_entries:
            # A regular file with the same basename is already placed beside llama-server.
            continue
        target = _ensure_within_directory(resolved_dest, resolved_dest / name, member_name=name)
        if target.exists() or target.is_symlink():
            target.unlink()

        link_target: str | None = None
        if immediate_name in placed_names and immediate_name != name:
            link_target = immediate_name
        elif resolved_target.name in regular_entries and resolved_target.name != name:
            link_target = resolved_target.name

        if link_target is not None and os.name != "nt":
            _ensure_within_directory(resolved_dest, resolved_dest / link_target, member_name=link_target)
            os.symlink(link_target, target)
        else:
            source_file = (
                resolved_dest / resolved_target.name
                if resolved_target.name in regular_entries
                else resolved_target
            )
            shutil.copy2(source_file, target)
        placed.append(target)

    if not placed:
        raise FileNotFoundError(
            f"Companion archive {archive_path.name!r} did not contain any shared libraries (.so/.dll/.dylib)"
        )
    return placed


def _find_extracted_binary(root_dir: Path, binary_name: str) -> Path:
    """Locate the target ``llama-server`` binary inside an extracted release tree."""

    direct = root_dir / binary_name
    if direct.is_file():
        return direct
    matches = sorted(
        path
        for path in root_dir.rglob(binary_name)
        if path.is_file() and path.resolve().is_relative_to(root_dir.resolve())
    )
    if not matches:
        raise FileNotFoundError(f"Extracted release archive does not contain {binary_name!r}")
    return matches[0]


def _clear_macos_quarantine(target_dir: Path) -> None:
    """Remove macOS Gatekeeper quarantine attributes on downloaded binaries."""

    if sys.platform != "darwin":
        return
    try:
        subprocess.run(
            ["xattr", "-dr", "com.apple.quarantine", str(target_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _download_verified_archive(
    *,
    url: str,
    dest_path: Path,
    expected_bytes: int,
    expected_sha256: str,
    timeout_seconds: float,
    progress_callback: Callable[[int, int], None] | None = None,
) -> str:
    """Stream-download an archive via httpx while verifying exact bytes and SHA-256."""

    digest = hashlib.sha256()
    received = 0
    with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            with dest_path.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    if progress_callback is not None:
                        try:
                            progress_callback(received, expected_bytes)
                        except Exception:
                            pass
    actual_sha256 = digest.hexdigest()
    if received != expected_bytes:
        dest_path.unlink(missing_ok=True)
        raise ValueError(
            f"Downloaded archive byte count mismatch for {url}: got {received}, expected {expected_bytes}"
        )
    if actual_sha256 != expected_sha256:
        dest_path.unlink(missing_ok=True)
        raise ValueError(
            f"Downloaded archive SHA-256 mismatch for {url}: got {actual_sha256}, expected {expected_sha256}"
        )
    return actual_sha256


def resolve_llama_server_binary(
    *,
    app_data_dir: str | Path | None = None,
    manifest_path: str | Path = DEFAULT_RELEASES_MANIFEST,
    platform_key: str | None = None,
) -> VerifiedBinary:
    """Locate and verify a local ``llama-server`` binary without downloading anything.

    Respects ``AGRONOMY_LLAMA_SERVER_BIN`` first. Otherwise checks the pinned
    install directory ``<app_data_dir>/bin/llama-server/<tag>/`` against its
    verified install receipt and recomputes the executable SHA-256.
    Raises ``LocalModelSnapshotUnavailable`` if missing or unverified.
    """

    env_bin = os.getenv("AGRONOMY_LLAMA_SERVER_BIN", "").strip()
    if env_bin:
        candidate = Path(env_bin).expanduser()
        if not candidate.is_file():
            raise LocalModelSnapshotUnavailable(
                f"AGRONOMY_LLAMA_SERVER_BIN does not point to an existing file: {candidate}"
            )
        if os.name != "nt" and not os.access(candidate, os.X_OK):
            raise LocalModelSnapshotUnavailable(
                f"AGRONOMY_LLAMA_SERVER_BIN is not executable: {candidate}"
            )
        resolved = candidate.resolve(strict=True)
        binary_sha = sha256_file_verified(resolved)
        detected = platform_key or "custom"
        try:
            detected = platform_key or detect_platform_key()
        except RuntimeError:
            pass
        gpu_backend = "cpu" if "cpu" in detected else ("metal" if "macos" in detected else "gpu")
        default_ngl = 0 if gpu_backend == "cpu" else 99
        return VerifiedBinary(
            path=resolved,
            sha256=binary_sha,
            release_tag="custom_env",
            platform_key=detected,
            gpu_backend=gpu_backend,
            default_n_gpu_layers=default_ngl,
            source="env_override",
        )

    release_tag, platforms = load_releases_manifest(manifest_path)
    resolved_platform = platform_key or detect_platform_key()
    asset = platforms.get(resolved_platform)
    if asset is None:
        raise LocalModelSnapshotUnavailable(
            f"No pinned llama-server release asset for platform {resolved_platform!r}."
        )

    install_dir = default_app_data_dir(app_data_dir) / "bin" / "llama-server" / release_tag
    receipt_path = install_dir / INSTALL_RECEIPT_FILENAME
    if not receipt_path.is_file():
        raise LocalModelSnapshotUnavailable(
            f"Pinned llama-server ({release_tag}/{resolved_platform}) is not installed at {install_dir}. "
            "Run model/runtime setup to install the verified binary."
        )
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LocalModelSnapshotUnavailable(
            f"Installed llama-server receipt is unreadable at {receipt_path}."
        ) from exc

    expected_companions = [comp.sha256 for comp in asset.companion_archives]
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema_version") != INSTALL_RECEIPT_SCHEMA
        or receipt.get("release_tag") != release_tag
        or receipt.get("platform_key") != resolved_platform
        or receipt.get("archive_sha256") != asset.sha256
        or list(receipt.get("companion_archive_sha256s") or []) != expected_companions
    ):
        raise LocalModelSnapshotUnavailable(
            f"Installed llama-server receipt at {install_dir} does not match pinned release {release_tag}."
        )

    binary_rel = str(receipt.get("binary_relative_path") or "").strip()
    expected_binary_sha = str(receipt.get("binary_sha256") or "").strip().lower()
    if not binary_rel or not _SHA256_RE.fullmatch(expected_binary_sha):
        raise LocalModelSnapshotUnavailable(
            f"Installed llama-server receipt at {install_dir} is incomplete."
        )
    try:
        binary_path = _ensure_within_directory(install_dir, install_dir / binary_rel, member_name=binary_rel)
        if not binary_path.is_file():
            raise LocalModelSnapshotUnavailable(f"llama-server binary missing at {binary_path}.")
        if os.name != "nt" and not os.access(binary_path, os.X_OK):
            raise LocalModelSnapshotUnavailable(f"llama-server binary is not executable at {binary_path}.")
        actual_sha = sha256_file_verified(binary_path)
    except (OSError, ValueError) as exc:
        raise LocalModelSnapshotUnavailable(
            f"llama-server binary verification failed at {install_dir}: {exc}"
        ) from exc
    if actual_sha != expected_binary_sha:
        raise LocalModelSnapshotUnavailable(
            f"llama-server binary SHA-256 mismatch at {binary_path}; re-install required."
        )

    return VerifiedBinary(
        path=binary_path,
        sha256=actual_sha,
        release_tag=release_tag,
        platform_key=resolved_platform,
        gpu_backend=asset.gpu_backend,
        default_n_gpu_layers=asset.default_n_gpu_layers,
        source="managed_release",
    )


def install_llama_server_binary(
    *,
    app_data_dir: str | Path | None = None,
    manifest_path: str | Path = DEFAULT_RELEASES_MANIFEST,
    platform_key: str | None = None,
    timeout_seconds: float = 300.0,
    progress_callback: Callable[[int, int], None] | None = None,
) -> VerifiedBinary:
    """Download, SHA-256 verify, safely extract, and register pinned ``llama-server``."""

    try:
        return resolve_llama_server_binary(
            app_data_dir=app_data_dir,
            manifest_path=manifest_path,
            platform_key=platform_key,
        )
    except LocalModelSnapshotUnavailable:
        pass

    release_tag, platforms = load_releases_manifest(manifest_path)
    resolved_platform = platform_key or detect_platform_key()
    asset = platforms.get(resolved_platform)
    if asset is None:
        raise ValueError(f"No pinned llama-server release asset for platform {resolved_platform!r}")

    bin_parent = default_app_data_dir(app_data_dir) / "bin" / "llama-server"
    bin_parent.mkdir(parents=True, exist_ok=True)
    install_dir = bin_parent / release_tag

    staging_root = Path(tempfile.mkdtemp(prefix=f".staging-{release_tag}-", dir=str(bin_parent)))
    try:
        extract_dir = staging_root / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        # Download & extract primary archive
        primary_archive = staging_root / asset.asset_name
        _download_verified_archive(
            url=asset.url,
            dest_path=primary_archive,
            expected_bytes=asset.bytes,
            expected_sha256=asset.sha256,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
        if asset.archive_format == "tar.gz":
            safe_extract_tar_gz(primary_archive, extract_dir)
        else:
            safe_extract_zip(primary_archive, extract_dir)
        primary_archive.unlink(missing_ok=True)

        # Download & extract companion archives (e.g., cudart DLLs/SOs) directly beside llama-server
        binary_in_staging = _find_extracted_binary(extract_dir, asset.binary_name)
        binary_dir_in_staging = binary_in_staging.parent
        companion_shas: list[str] = []
        for idx, comp in enumerate(asset.companion_archives):
            comp_archive = staging_root / comp.asset_name
            comp_staging = staging_root / f"companion-{idx}"
            _download_verified_archive(
                url=comp.url,
                dest_path=comp_archive,
                expected_bytes=comp.bytes,
                expected_sha256=comp.sha256,
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
            )
            _extract_companion_shared_libraries(
                comp_archive,
                archive_format=comp.archive_format,
                dest_dir=binary_dir_in_staging,
                staging_dir=comp_staging,
            )
            comp_archive.unlink(missing_ok=True)
            shutil.rmtree(comp_staging, ignore_errors=True)
            companion_shas.append(comp.sha256)

        # Ensure executable permissions and remove macOS quarantine xattr.
        if os.name != "nt":
            os.chmod(binary_in_staging, 0o755)
        _clear_macos_quarantine(extract_dir)

        binary_sha = sha256_file_verified(binary_in_staging)
        binary_rel = binary_in_staging.resolve().relative_to(extract_dir.resolve()).as_posix()

        receipt = {
            "schema_version": INSTALL_RECEIPT_SCHEMA,
            "release_tag": release_tag,
            "platform_key": resolved_platform,
            "asset_name": asset.asset_name,
            "archive_sha256": asset.sha256,
            "companion_archive_sha256s": companion_shas,
            "binary_relative_path": binary_rel,
            "binary_sha256": binary_sha,
            "gpu_backend": asset.gpu_backend,
        }
        (extract_dir / INSTALL_RECEIPT_FILENAME).write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # Atomically replace any incomplete prior directory.
        backup_dir: Path | None = None
        if install_dir.exists():
            backup_dir = bin_parent / f".old-{release_tag}-{os.getpid()}"
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            install_dir.rename(backup_dir)
        extract_dir.rename(install_dir)
        if backup_dir is not None and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)

    return resolve_llama_server_binary(
        app_data_dir=app_data_dir,
        manifest_path=manifest_path,
        platform_key=resolved_platform,
    )


# ---------------------------------------------------------------------------
# Model catalog & GGUF asset resolution / verification / download
# ---------------------------------------------------------------------------


def load_model_catalog(
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
) -> tuple[str, tuple[CatalogModelSpec, ...]]:
    """Load and validate ``configs/model_catalog.json``."""

    target = Path(catalog_path)
    if not target.is_absolute():
        target = repo_path(target)
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != MODEL_CATALOG_SCHEMA:
        raise ValueError(f"Unsupported model catalog schema: {target}")
    default_model_id = str(payload.get("default_model_id") or "").strip()
    raw_models = payload.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise ValueError("Model catalog must define at least one model")

    specs: list[CatalogModelSpec] = []
    seen_ids: set[str] = set()
    for row in raw_models:
        if not isinstance(row, dict):
            raise ValueError("Model catalog entry must be an object")
        model_id = str(row.get("model_id") or "").strip()
        if not model_id or model_id in seen_ids:
            raise ValueError(f"Duplicate or empty model_id in catalog: {model_id!r}")
        seen_ids.add(model_id)

        mmproj_raw = row.get("mmproj")
        mmproj: MmprojSpec | None = None
        if mmproj_raw is not None:
            if not isinstance(mmproj_raw, dict):
                raise ValueError(f"Invalid mmproj entry for {model_id!r}")
            mmproj = MmprojSpec(
                filename=_validate_filename(mmproj_raw.get("filename"), field_name="mmproj.filename"),
                bytes=_validate_positive_int(mmproj_raw.get("bytes"), field_name="mmproj.bytes"),
                sha256=_validate_sha256(mmproj_raw.get("sha256"), field_name="mmproj.sha256"),
                optional=bool(mmproj_raw.get("optional", True)),
            )

        mtp_raw = row.get("mtp_draft")
        mtp_draft: MtpDraftSpec | None = None
        if mtp_raw is not None:
            if not isinstance(mtp_raw, dict):
                raise ValueError(f"Invalid mtp_draft entry for {model_id!r}")
            mtp_draft = MtpDraftSpec(
                filename=_validate_filename(mtp_raw.get("filename"), field_name="mtp_draft.filename"),
                bytes=_validate_positive_int(mtp_raw.get("bytes"), field_name="mtp_draft.bytes"),
                sha256=_validate_sha256(mtp_raw.get("sha256"), field_name="mtp_draft.sha256"),
                draft_n_max=_validate_positive_int(
                    mtp_raw.get("draft_n_max", 3), field_name="mtp_draft.draft_n_max"
                ),
                optional=bool(mtp_raw.get("optional", True)),
            )

        defaults = row.get("runtime_defaults") if isinstance(row.get("runtime_defaults"), dict) else {}
        specs.append(
            CatalogModelSpec(
                model_id=model_id,
                label=str(row.get("label") or model_id),
                family=str(row.get("family") or "generic").strip().lower(),
                role=str(row.get("role") or "optional").strip().lower(),
                quality_gate=str(row.get("quality_gate") or "uncalibrated_custom").strip(),
                license=str(row.get("license") or "unknown").strip(),
                gated=bool(row.get("gated", False)),
                repo_id=str(row.get("repo_id") or "").strip(),
                revision=str(row.get("revision") or "").strip(),
                quantization=str(row.get("quantization") or "").strip(),
                filename=_validate_filename(row.get("filename"), field_name="filename"),
                bytes=_validate_positive_int(row.get("bytes"), field_name="bytes"),
                sha256=_validate_sha256(row.get("sha256"), field_name="sha256"),
                mmproj=mmproj,
                mtp_draft=mtp_draft,
                recommended_min_ram_gb=int(row.get("recommended_min_ram_gb", 8)),
                context_size=int(defaults.get("context_size", 8192)),
                kv_cache_type=str(defaults.get("kv_cache_type", "f16")).strip().lower(),
                flash_attention=bool(defaults.get("flash_attention", True)),
                reasoning_budget=int(defaults.get("reasoning_budget", 0)),
                reasoning_format=str(defaults.get("reasoning_format", "deepseek")).strip(),
                default_max_tokens=int(defaults.get("default_max_tokens", 640)),
                temperature=float(defaults.get("temperature", 0.0)),
                top_p=float(defaults.get("top_p", 0.9)),
                top_k=int(defaults.get("top_k", 0)),
                seed=int(defaults["seed"]) if defaults.get("seed") is not None else None,
            )
        )
    if default_model_id not in seen_ids:
        raise ValueError(f"default_model_id {default_model_id!r} not present in catalog models")
    return default_model_id, tuple(specs)


def find_catalog_model(
    model_id: str,
    *,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
) -> CatalogModelSpec | None:
    """Look up a catalog model by canonical ``model_id``, ``repo_id``, or GGUF filename."""

    query = str(model_id or "").strip()
    if not query:
        return None
    _, models = load_model_catalog(catalog_path)
    for spec in models:
        if query in {spec.model_id, spec.repo_id, spec.filename}:
            return spec
    return None


def models_dir(app_data_dir: str | Path | None = None) -> Path:
    """Return the managed GGUF models directory ``<app_data_dir>/models``."""

    return default_app_data_dir(app_data_dir) / "models"


def verify_gguf_file(
    path: str | Path,
    *,
    expected_sha256: str | None = None,
    expected_bytes: int | None = None,
) -> str:
    """Verify a local GGUF file exists, is non-empty, and matches optional size/SHA-256."""

    target = Path(path).expanduser()
    if not target.is_file():
        raise LocalModelSnapshotUnavailable(
            f"Local GGUF model file is missing: {target}. Download the model from Answer model settings."
        )
    try:
        resolved = target.resolve(strict=True)
        size = resolved.stat().st_size
    except OSError as exc:
        raise LocalModelSnapshotUnavailable(f"Local GGUF model file is unreadable: {target}") from exc
    if size <= 0:
        raise LocalModelSnapshotUnavailable(f"Local GGUF model file is empty: {resolved}")
    if expected_bytes is not None and size != expected_bytes:
        raise LocalModelSnapshotUnavailable(
            f"Local GGUF byte count mismatch for {resolved.name}: got {size}, expected {expected_bytes}."
        )
    actual_sha = sha256_file_verified(resolved)
    if expected_sha256 is not None and actual_sha != expected_sha256.strip().lower():
        raise LocalModelSnapshotUnavailable(
            f"Local GGUF SHA-256 mismatch for {resolved.name}: expected {expected_sha256}, got {actual_sha}."
        )
    return actual_sha


def catalog_model_local_path(spec: CatalogModelSpec, *, app_data_dir: str | Path | None = None) -> Path:
    """Return the canonical on-disk path for a catalog GGUF file."""

    return models_dir(app_data_dir) / spec.model_id / spec.filename


def catalog_mmproj_local_path(spec: CatalogModelSpec, *, app_data_dir: str | Path | None = None) -> Path | None:
    """Return the canonical on-disk path for a catalog model's optional mmproj GGUF."""

    if spec.mmproj is None:
        return None
    return models_dir(app_data_dir) / spec.model_id / spec.mmproj.filename


def catalog_mtp_draft_local_path(spec: CatalogModelSpec, *, app_data_dir: str | Path | None = None) -> Path | None:
    """Return the canonical on-disk path for a catalog model's optional MTP draft GGUF."""

    if spec.mtp_draft is None:
        return None
    return models_dir(app_data_dir) / spec.model_id / spec.mtp_draft.filename


def resolve_local_gguf(
    model_id_or_path: str | Path,
    *,
    app_data_dir: str | Path | None = None,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
    require_mmproj: bool = False,
    use_mtp_draft: bool = True,
    require_mtp_draft: bool = False,
    mtp_draft_n_max: int | None = None,
) -> LlamaServerModelSpec:
    """Resolve and verify a local GGUF (pinned catalog entry or user drop-in path)."""

    raw = str(model_id_or_path).strip()
    if not raw:
        raise LocalModelSnapshotUnavailable("Model identifier or GGUF path must be non-empty.")

    if mtp_draft_n_max is not None:
        if isinstance(mtp_draft_n_max, bool) or not isinstance(mtp_draft_n_max, int) or mtp_draft_n_max <= 0:
            raise ValueError("mtp_draft_n_max must be a positive integer")

    spec = find_catalog_model(raw, catalog_path=catalog_path)
    if spec is not None:
        gguf_path = catalog_model_local_path(spec, app_data_dir=app_data_dir)
        verify_gguf_file(gguf_path, expected_sha256=spec.sha256, expected_bytes=spec.bytes)
        mmproj_path: Path | None = None
        mmproj_sha: str | None = None
        mmproj_bytes: int | None = None
        if spec.mmproj is not None:
            candidate_mmproj = catalog_mmproj_local_path(spec, app_data_dir=app_data_dir)
            if candidate_mmproj is not None and candidate_mmproj.is_file():
                verify_gguf_file(
                    candidate_mmproj,
                    expected_sha256=spec.mmproj.sha256,
                    expected_bytes=spec.mmproj.bytes,
                )
                mmproj_path = candidate_mmproj.resolve()
                mmproj_sha = spec.mmproj.sha256
                mmproj_bytes = spec.mmproj.bytes
            elif require_mmproj:
                raise LocalModelSnapshotUnavailable(
                    f"Required mmproj file {spec.mmproj.filename} is missing for {spec.model_id}."
                )

        mtp_draft_path: Path | None = None
        mtp_draft_sha: str | None = None
        mtp_draft_bytes: int | None = None
        resolved_mtp_n_max = 3
        if use_mtp_draft or require_mtp_draft:
            if spec.mtp_draft is not None:
                candidate_mtp = catalog_mtp_draft_local_path(spec, app_data_dir=app_data_dir)
                if candidate_mtp is not None and candidate_mtp.is_file():
                    verify_gguf_file(
                        candidate_mtp,
                        expected_sha256=spec.mtp_draft.sha256,
                        expected_bytes=spec.mtp_draft.bytes,
                    )
                    mtp_draft_path = candidate_mtp.resolve()
                    mtp_draft_sha = spec.mtp_draft.sha256
                    mtp_draft_bytes = spec.mtp_draft.bytes
                    resolved_mtp_n_max = (
                        int(mtp_draft_n_max)
                        if mtp_draft_n_max is not None
                        else int(spec.mtp_draft.draft_n_max)
                    )
                elif require_mtp_draft:
                    raise LocalModelSnapshotUnavailable(
                        f"Required MTP draft file {spec.mtp_draft.filename} is missing for {spec.model_id}."
                    )
            elif require_mtp_draft:
                raise LocalModelSnapshotUnavailable(
                    f"Catalog model {spec.model_id} does not define an MTP draft GGUF."
                )

        return LlamaServerModelSpec(
            model_id=spec.model_id,
            gguf_path=gguf_path.resolve(),
            expected_sha256=spec.sha256,
            expected_bytes=spec.bytes,
            model_revision=spec.revision,
            family=spec.family,
            mmproj_path=mmproj_path,
            mmproj_expected_sha256=mmproj_sha,
            mmproj_expected_bytes=mmproj_bytes,
            mtp_draft_path=mtp_draft_path,
            mtp_draft_expected_sha256=mtp_draft_sha,
            mtp_draft_expected_bytes=mtp_draft_bytes,
            mtp_draft_n_max=resolved_mtp_n_max,
            context_size=spec.context_size,
            kv_cache_type=spec.kv_cache_type,
            flash_attention=spec.flash_attention,
            reasoning_budget=spec.reasoning_budget,
            reasoning_format=spec.reasoning_format,
        )

    # Check direct filesystem path or drop-in filename under <app_data_dir>/models/
    direct = Path(raw).expanduser()
    if not direct.is_file():
        drop_in = models_dir(app_data_dir) / raw
        if drop_in.is_file():
            direct = drop_in
        elif not raw.endswith(".gguf"):
            drop_in_gguf = models_dir(app_data_dir) / f"{raw}.gguf"
            if drop_in_gguf.is_file():
                direct = drop_in_gguf
    actual_sha = verify_gguf_file(direct)
    resolved = direct.resolve()
    return LlamaServerModelSpec(
        model_id=resolved.stem,
        gguf_path=resolved,
        expected_sha256=actual_sha,
        expected_bytes=resolved.stat().st_size,
        model_revision=None,
        family="custom_gguf",
    )


def discover_drop_in_ggufs(
    *,
    app_data_dir: str | Path | None = None,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
) -> tuple[DropInModelSpec, ...]:
    """Discover user-supplied ``*.gguf`` files directly inside ``<app_data_dir>/models/``."""

    root = models_dir(app_data_dir)
    if not root.is_dir():
        return ()
    _, catalog_models = load_model_catalog(catalog_path)
    catalog_filenames = {spec.filename for spec in catalog_models}
    catalog_filenames.update(
        spec.mtp_draft.filename for spec in catalog_models if spec.mtp_draft is not None
    )
    discovered: list[DropInModelSpec] = []
    for path in sorted(root.glob("*.gguf")):
        if not path.is_file() or path.name.lower().startswith(("mmproj", "mtp-")):
            continue
        if path.name in catalog_filenames:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size <= 0:
            continue
        discovered.append(
            DropInModelSpec(
                model_id=f"local:{path.stem}",
                label=f"{path.stem} (local GGUF)",
                path=path.resolve(),
                bytes=size,
            )
        )
    return tuple(discovered)


def download_catalog_model(
    model_id: str,
    *,
    app_data_dir: str | Path | None = None,
    catalog_path: str | Path = DEFAULT_MODEL_CATALOG,
    include_mmproj: bool = False,
    include_mtp_draft: bool = True,
) -> LlamaServerModelSpec:
    """Anonymously download (``token=False``) and SHA-256 verify a pinned catalog GGUF."""

    spec = find_catalog_model(model_id, catalog_path=catalog_path)
    if spec is None:
        raise ValueError(f"Unknown catalog model_id: {model_id!r}")
    if spec.gated:
        raise ValueError(f"Catalog model {spec.model_id!r} is marked gated and cannot be downloaded anonymously.")

    target_dir = models_dir(app_data_dir) / spec.model_id
    target_dir.mkdir(parents=True, exist_ok=True)
    gguf_dest = target_dir / spec.filename

    def _ensure_file(filename: str, expected_sha256: str, expected_bytes: int) -> Path:
        dest = target_dir / filename
        try:
            verify_gguf_file(dest, expected_sha256=expected_sha256, expected_bytes=expected_bytes)
            return dest
        except LocalModelSnapshotUnavailable:
            pass
        from huggingface_hub import hf_hub_download

        downloaded = Path(
            hf_hub_download(
                repo_id=spec.repo_id,
                filename=filename,
                revision=spec.revision,
                local_dir=str(target_dir),
                token=False,
            )
        )
        if downloaded.resolve() != dest.resolve():
            shutil.copy2(downloaded, dest)
        verify_gguf_file(dest, expected_sha256=expected_sha256, expected_bytes=expected_bytes)
        return dest

    _ensure_file(spec.filename, spec.sha256, spec.bytes)
    if include_mmproj and spec.mmproj is not None:
        _ensure_file(spec.mmproj.filename, spec.mmproj.sha256, spec.mmproj.bytes)
    if include_mtp_draft and spec.mtp_draft is not None:
        _ensure_file(spec.mtp_draft.filename, spec.mtp_draft.sha256, spec.mtp_draft.bytes)

    return resolve_local_gguf(
        spec.model_id,
        app_data_dir=app_data_dir,
        catalog_path=catalog_path,
        require_mmproj=include_mmproj and spec.mmproj is not None,
        use_mtp_draft=include_mtp_draft,
        require_mtp_draft=include_mtp_draft and spec.mtp_draft is not None,
    )

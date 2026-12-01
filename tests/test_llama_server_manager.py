"""Unit tests for binary_installer, model catalog, and LlamaServerManager."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import threading
import time
import zipfile

import pytest

from agronomy_agent.inference.binary_installer import (
    DEFAULT_MODEL_CATALOG,
    DEFAULT_RELEASES_MANIFEST,
    detect_platform_key,
    discover_drop_in_ggufs,
    find_catalog_model,
    install_llama_server_binary,
    load_model_catalog,
    load_releases_manifest,
    resolve_llama_server_binary,
    resolve_local_gguf,
    safe_extract_tar_gz,
    safe_extract_zip,
    verify_gguf_file,
)
from agronomy_agent.inference.llama_server_manager import (
    LlamaServerManager,
    build_server_command,
)
from agronomy_agent.inference.protocol import LlamaServerModelSpec
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_fake_llama_server_script(path: Path, *, mode: str = "healthy") -> Path:
    """Create a tiny real Python executable that mimics llama-server /health."""

    script = f'''#!{sys.executable}
import http.server
import json
import signal
import sys
import time

args = sys.argv[1:]
port = 0
api_key = ""
model_path = ""
for idx, arg in enumerate(args):
    if arg == "--port" and idx + 1 < len(args):
        port = int(args[idx + 1])
    elif arg == "--api-key" and idx + 1 < len(args):
        api_key = args[idx + 1]
    elif arg == "-m" and idx + 1 < len(args):
        model_path = args[idx + 1]

mode = {mode!r}
if mode == "crash_early":
    sys.stderr.write("fatal: simulated invalid gguf header\\n")
    sys.stderr.flush()
    sys.exit(2)

health_calls = 0

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *a):
        pass

    def do_GET(self):
        global health_calls
        auth = self.headers.get("Authorization", "")
        if api_key and auth != f"Bearer {{api_key}}":
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/health":
            health_calls += 1
            if mode == "slow_start" and health_calls == 1:
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({{"error": {{"message": "Loading model"}}}}).encode())
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({{"status": "ok", "model": model_path}}).encode())
            return
        self.send_response(404)
        self.end_headers()

server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)

def _handle_term(signum, frame):
    threading_stop = True
    sys.exit(0)

signal.signal(signal.SIGTERM, _handle_term)
try:
    server.serve_forever(poll_interval=0.05)
except SystemExit:
    pass
finally:
    server.server_close()
'''
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_pinned_manifests_load_and_validate() -> None:
    tag, platforms = load_releases_manifest(DEFAULT_RELEASES_MANIFEST)
    assert tag == "b12774"
    for required in ("macos-arm64", "win-vulkan-x64", "win-cuda-x64", "linux-cuda-x64", "linux-cpu-x64"):
        assert required in platforms
        asset = platforms[required]
        assert len(asset.sha256) == 64
        assert asset.bytes > 0
        assert asset.url.startswith("https://github.com/ggml-org/llama.cpp/releases/download/")

    default_id, models = load_model_catalog(DEFAULT_MODEL_CATALOG)
    assert default_id == "gemma-4-e2b-it"
    by_id = {m.model_id: m for m in models}
    assert "gemma-4-e2b-it" in by_id
    assert "gemma-4-e4b-it" in by_id
    assert "qwen-3-4b" in by_id
    assert "llama-3.1-8b-instruct" in by_id

    e2b = by_id["gemma-4-e2b-it"]
    assert e2b.role == "active_release"
    assert e2b.gated is False
    assert e2b.license == "apache-2.0"
    assert e2b.kv_cache_type == "f16"
    assert e2b.mmproj is not None and e2b.mmproj.optional is True
    assert find_catalog_model(e2b.repo_id) == e2b


def test_detect_platform_key_matrix() -> None:
    assert detect_platform_key(system="Darwin", machine="arm64") == "macos-arm64"
    assert detect_platform_key(system="Windows", machine="AMD64", nvidia_gpu=True) == "win-cuda-x64"
    assert detect_platform_key(system="Windows", machine="AMD64", nvidia_gpu=False) == "win-vulkan-x64"
    assert detect_platform_key(system="Linux", machine="x86_64", nvidia_gpu=True) == "linux-cuda-x64"
    assert detect_platform_key(system="Linux", machine="x86_64", nvidia_gpu=False) == "linux-cpu-x64"
    with pytest.raises(RuntimeError):
        detect_platform_key(system="Darwin", machine="x86_64")


def test_safe_extract_zip_blocks_zip_slip_and_symlinks(tmp_path: Path) -> None:
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwned")
    with pytest.raises(ValueError, match="traversal"):
        safe_extract_zip(evil_zip, tmp_path / "out1")

    abs_zip = tmp_path / "abs.zip"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/etc/evil.txt", "pwned")
    with pytest.raises(ValueError, match="absolute"):
        safe_extract_zip(abs_zip, tmp_path / "out2")

    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="symlink"):
        safe_extract_zip(sym_zip, tmp_path / "out3")


def test_safe_extract_tar_gz_blocks_tar_slip_and_allows_internal_symlink(tmp_path: Path) -> None:
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../../escape.txt")
        data = b"pwned"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="traversal"):
        safe_extract_tar_gz(evil_tar, tmp_path / "out_evil")

    evil_sym_tar = tmp_path / "evil_sym.tar.gz"
    with tarfile.open(evil_sym_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="bin/escape_link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../../../etc/passwd"
        tf.addfile(info)
    with pytest.raises(ValueError, match="escaping"):
        safe_extract_tar_gz(evil_sym_tar, tmp_path / "out_sym")

    good_tar = tmp_path / "good.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        payload = b"#!/bin/sh\necho ok\n"
        bin_info = tarfile.TarInfo(name="llama-b12774/llama-server")
        bin_info.size = len(payload)
        bin_info.mode = 0o755
        tf.addfile(bin_info, io.BytesIO(payload))

        lib_data = b"dylib-bytes"
        lib_info = tarfile.TarInfo(name="llama-b12774/libggml.0.dylib")
        lib_info.size = len(lib_data)
        tf.addfile(lib_info, io.BytesIO(lib_data))

        link_info = tarfile.TarInfo(name="llama-b12774/libggml.dylib")
        link_info.type = tarfile.SYMTYPE
        link_info.linkname = "libggml.0.dylib"
        tf.addfile(link_info)

    dest = tmp_path / "out_good"
    safe_extract_tar_gz(good_tar, dest)
    assert (dest / "llama-b12774" / "llama-server").is_file()
    assert (dest / "llama-b12774" / "libggml.dylib").is_symlink()
    assert (dest / "llama-b12774" / "libggml.dylib").read_bytes() == b"dylib-bytes"


def test_install_and_verify_pinned_binary_and_detect_tampering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGRONOMY_LLAMA_SERVER_BIN", raising=False)
    archive_path = tmp_path / "llama-test.tar.gz"
    bin_bytes = b"#!/bin/sh\necho llama-server-test\n"
    with tarfile.open(archive_path, "w:gz") as tf:
        info = tarfile.TarInfo(name="llama-test/llama-server")
        info.size = len(bin_bytes)
        info.mode = 0o644  # deliberately non-executable so installer must chmod 0755
        tf.addfile(info, io.BytesIO(bin_bytes))

    archive_bytes = archive_path.read_bytes()
    manifest_path = tmp_path / "releases.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.llama_server_releases.v1",
                "release_tag": "b99999",
                "platforms": {
                    "macos-arm64": {
                        "asset_name": "llama-test.tar.gz",
                        "archive_format": "tar.gz",
                        "binary_name": "llama-server",
                        "gpu_backend": "metal",
                        "default_n_gpu_layers": 99,
                        "bytes": len(archive_bytes),
                        "sha256": _sha256_bytes(archive_bytes),
                        "url": "https://example.invalid/llama-test.tar.gz",
                        "companion_archives": [],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    def _fake_download(*, url: str, dest_path: Path, expected_bytes: int, expected_sha256: str, **kwargs):
        dest_path.write_bytes(archive_bytes)
        assert len(archive_bytes) == expected_bytes
        actual = _sha256_bytes(archive_bytes)
        assert actual == expected_sha256
        return actual

    monkeypatch.setattr("agronomy_agent.inference.binary_installer._download_verified_archive", _fake_download)

    app_data = tmp_path / "app-data"
    with pytest.raises(LocalModelSnapshotUnavailable):
        resolve_llama_server_binary(app_data_dir=app_data, manifest_path=manifest_path, platform_key="macos-arm64")

    installed = install_llama_server_binary(
        app_data_dir=app_data,
        manifest_path=manifest_path,
        platform_key="macos-arm64",
    )
    assert installed.path.is_file()
    assert os.access(installed.path, os.X_OK)
    assert installed.sha256 == _sha256_bytes(bin_bytes)
    assert installed.release_tag == "b99999"

    # Tampering with the installed binary must fail verification.
    installed.path.write_bytes(b"#!/bin/sh\necho tampered\n")
    with pytest.raises(LocalModelSnapshotUnavailable, match="SHA-256 mismatch"):
        resolve_llama_server_binary(app_data_dir=app_data, manifest_path=manifest_path, platform_key="macos-arm64")


def test_install_flattens_nested_companion_tar_gz_and_zip_shared_libraries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGRONOMY_LLAMA_SERVER_BIN", raising=False)

    # 1. Linux CUDA primary .tar.gz + nested-subdir companion .tar.gz with .so.12 files & symlinks.
    linux_primary_path = tmp_path / "llama-b12774-bin-ubuntu-cuda-12.8-x64.tar.gz"
    linux_bin_bytes = b"#!/bin/sh\necho llama-server-linux-cuda\n"
    with tarfile.open(linux_primary_path, "w:gz") as tf:
        for name, data, mode in (
            ("llama-b12774/llama-server", linux_bin_bytes, 0o755),
            ("llama-b12774/libggml-cuda.so", b"ggml-cuda-so", 0o644),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))

    linux_comp_path = tmp_path / "cudart-llama-b12774-bin-ubuntu-cuda-12.8-x64.tar.gz"
    nested_prefix = "cudart-llama-b12774-bin-ubuntu-cuda-12.8-x64"
    with tarfile.open(linux_comp_path, "w:gz") as tf:
        for name, data in (
            (f"{nested_prefix}/libcudart.so.12.8.90", b"cudart-real-bytes"),
            (f"{nested_prefix}/libcublas.so.12", b"cublas-real-bytes"),
            (f"{nested_prefix}/libcublasLt.so.12", b"cublasLt-real-bytes"),
            (f"{nested_prefix}/LICENSE", b"NVIDIA EULA"),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))

        link_so12 = tarfile.TarInfo(name=f"{nested_prefix}/libcudart.so.12")
        link_so12.type = tarfile.SYMTYPE
        link_so12.linkname = "libcudart.so.12.8.90"
        tf.addfile(link_so12)

        link_so = tarfile.TarInfo(name=f"{nested_prefix}/libcudart.so")
        link_so.type = tarfile.SYMTYPE
        link_so.linkname = "libcudart.so.12"
        tf.addfile(link_so)

    # 2. Windows CUDA primary .zip + nested-subdir companion .zip with .dll files.
    win_primary_path = tmp_path / "llama-b12774-bin-win-cuda-12.4-x64.zip"
    win_bin_bytes = b"MZ-fake-llama-server-exe"
    with zipfile.ZipFile(win_primary_path, "w") as zf:
        zf.writestr("llama-b12774/llama-server.exe", win_bin_bytes)
        zf.writestr("llama-b12774/ggml-cuda.dll", b"ggml-cuda-dll")

    win_comp_path = tmp_path / "cudart-llama-bin-win-cuda-12.4-x64.zip"
    win_nested_prefix = "cudart-llama-bin-win-cuda-12.4-x64"
    with zipfile.ZipFile(win_comp_path, "w") as zf:
        zf.writestr(f"{win_nested_prefix}/cudart64_12.dll", b"cudart64-dll-bytes")
        zf.writestr(f"{win_nested_prefix}/cublas64_12.dll", b"cublas64-dll-bytes")
        zf.writestr(f"{win_nested_prefix}/cublasLt64_12.dll", b"cublasLt64-dll-bytes")
        zf.writestr(f"{win_nested_prefix}/README.txt", b"readme")

    archives_by_url = {
        "https://example.invalid/linux-primary.tar.gz": linux_primary_path.read_bytes(),
        "https://example.invalid/linux-cudart.tar.gz": linux_comp_path.read_bytes(),
        "https://example.invalid/win-primary.zip": win_primary_path.read_bytes(),
        "https://example.invalid/win-cudart.zip": win_comp_path.read_bytes(),
    }

    manifest_path = tmp_path / "releases_cuda.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.llama_server_releases.v1",
                "release_tag": "b12774",
                "platforms": {
                    "linux-cuda-x64": {
                        "asset_name": linux_primary_path.name,
                        "archive_format": "tar.gz",
                        "binary_name": "llama-server",
                        "gpu_backend": "cuda",
                        "default_n_gpu_layers": 99,
                        "bytes": len(archives_by_url["https://example.invalid/linux-primary.tar.gz"]),
                        "sha256": _sha256_bytes(archives_by_url["https://example.invalid/linux-primary.tar.gz"]),
                        "url": "https://example.invalid/linux-primary.tar.gz",
                        "companion_archives": [
                            {
                                "asset_name": linux_comp_path.name,
                                "archive_format": "tar.gz",
                                "bytes": len(archives_by_url["https://example.invalid/linux-cudart.tar.gz"]),
                                "sha256": _sha256_bytes(archives_by_url["https://example.invalid/linux-cudart.tar.gz"]),
                                "url": "https://example.invalid/linux-cudart.tar.gz",
                            }
                        ],
                    },
                    "win-cuda-x64": {
                        "asset_name": win_primary_path.name,
                        "archive_format": "zip",
                        "binary_name": "llama-server.exe",
                        "gpu_backend": "cuda",
                        "default_n_gpu_layers": 99,
                        "bytes": len(archives_by_url["https://example.invalid/win-primary.zip"]),
                        "sha256": _sha256_bytes(archives_by_url["https://example.invalid/win-primary.zip"]),
                        "url": "https://example.invalid/win-primary.zip",
                        "companion_archives": [
                            {
                                "asset_name": win_comp_path.name,
                                "archive_format": "zip",
                                "bytes": len(archives_by_url["https://example.invalid/win-cudart.zip"]),
                                "sha256": _sha256_bytes(archives_by_url["https://example.invalid/win-cudart.zip"]),
                                "url": "https://example.invalid/win-cudart.zip",
                            }
                        ],
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    def _fake_download(*, url: str, dest_path: Path, expected_bytes: int, expected_sha256: str, **kwargs):
        data = archives_by_url[url]
        assert len(data) == expected_bytes
        actual = _sha256_bytes(data)
        assert actual == expected_sha256
        dest_path.write_bytes(data)
        return actual

    monkeypatch.setattr("agronomy_agent.inference.binary_installer._download_verified_archive", _fake_download)

    # Verify Linux CUDA companion .so.12 files & symlinks land directly beside llama-server.
    linux_app_data = tmp_path / "app-data-linux"
    linux_installed = install_llama_server_binary(
        app_data_dir=linux_app_data,
        manifest_path=manifest_path,
        platform_key="linux-cuda-x64",
    )
    linux_bin_dir = linux_installed.path.parent
    assert linux_installed.path.name == "llama-server"
    assert (linux_bin_dir / "libggml-cuda.so").read_bytes() == b"ggml-cuda-so"
    assert (linux_bin_dir / "libcudart.so.12.8.90").read_bytes() == b"cudart-real-bytes"
    assert (linux_bin_dir / "libcudart.so.12").is_symlink()
    assert os.readlink(linux_bin_dir / "libcudart.so.12") == "libcudart.so.12.8.90"
    assert (linux_bin_dir / "libcudart.so.12").read_bytes() == b"cudart-real-bytes"
    assert (linux_bin_dir / "libcudart.so").is_symlink()
    assert os.readlink(linux_bin_dir / "libcudart.so") == "libcudart.so.12"
    assert (linux_bin_dir / "libcudart.so").read_bytes() == b"cudart-real-bytes"
    assert (linux_bin_dir / "libcublas.so.12").read_bytes() == b"cublas-real-bytes"
    assert (linux_bin_dir / "libcublasLt.so.12").read_bytes() == b"cublasLt-real-bytes"
    assert not (linux_bin_dir / nested_prefix).exists()
    assert not (linux_bin_dir / "LICENSE").exists()

    # Verify Windows CUDA companion .dll files land directly beside llama-server.exe.
    win_app_data = tmp_path / "app-data-win"
    win_installed = install_llama_server_binary(
        app_data_dir=win_app_data,
        manifest_path=manifest_path,
        platform_key="win-cuda-x64",
    )
    win_bin_dir = win_installed.path.parent
    assert win_installed.path.name == "llama-server.exe"
    assert (win_bin_dir / "ggml-cuda.dll").read_bytes() == b"ggml-cuda-dll"
    assert (win_bin_dir / "cudart64_12.dll").read_bytes() == b"cudart64-dll-bytes"
    assert (win_bin_dir / "cublas64_12.dll").read_bytes() == b"cublas64-dll-bytes"
    assert (win_bin_dir / "cublasLt64_12.dll").read_bytes() == b"cublasLt64-dll-bytes"
    assert not (win_bin_dir / win_nested_prefix).exists()
    assert not (win_bin_dir / "README.txt").exists()


def test_companion_extraction_blocks_zip_slip_and_tar_slip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGRONOMY_LLAMA_SERVER_BIN", raising=False)

    primary_tar = tmp_path / "primary.tar.gz"
    with tarfile.open(primary_tar, "w:gz") as tf:
        data = b"#!/bin/sh\necho ok\n"
        info = tarfile.TarInfo(name="llama-b12774/llama-server")
        info.size = len(data)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(data))

    evil_comp_tar = tmp_path / "evil-comp.tar.gz"
    with tarfile.open(evil_comp_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="cudart/libcudart.so.12")
        info.type = tarfile.SYMTYPE
        info.linkname = "../../../../etc/passwd"
        tf.addfile(info)

    evil_comp_zip = tmp_path / "evil-comp.zip"
    with zipfile.ZipFile(evil_comp_zip, "w") as zf:
        zf.writestr("../escape.dll", b"evil")

    primary_bytes = primary_tar.read_bytes()
    evil_tar_bytes = evil_comp_tar.read_bytes()
    evil_zip_bytes = evil_comp_zip.read_bytes()
    by_url = {
        "https://example.invalid/primary.tar.gz": primary_bytes,
        "https://example.invalid/evil.tar.gz": evil_tar_bytes,
        "https://example.invalid/evil.zip": evil_zip_bytes,
    }

    manifest_path = tmp_path / "evil_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": "open_agronomy_agent.llama_server_releases.v1",
                "release_tag": "b12774",
                "platforms": {
                    "linux-cuda-x64": {
                        "asset_name": "primary.tar.gz",
                        "archive_format": "tar.gz",
                        "binary_name": "llama-server",
                        "gpu_backend": "cuda",
                        "default_n_gpu_layers": 99,
                        "bytes": len(primary_bytes),
                        "sha256": _sha256_bytes(primary_bytes),
                        "url": "https://example.invalid/primary.tar.gz",
                        "companion_archives": [
                            {
                                "asset_name": "evil-comp.tar.gz",
                                "archive_format": "tar.gz",
                                "bytes": len(evil_tar_bytes),
                                "sha256": _sha256_bytes(evil_tar_bytes),
                                "url": "https://example.invalid/evil.tar.gz",
                            }
                        ],
                    },
                    "win-cuda-x64": {
                        "asset_name": "primary.tar.gz",
                        "archive_format": "tar.gz",
                        "binary_name": "llama-server",
                        "gpu_backend": "cuda",
                        "default_n_gpu_layers": 99,
                        "bytes": len(primary_bytes),
                        "sha256": _sha256_bytes(primary_bytes),
                        "url": "https://example.invalid/primary.tar.gz",
                        "companion_archives": [
                            {
                                "asset_name": "evil-comp.zip",
                                "archive_format": "zip",
                                "bytes": len(evil_zip_bytes),
                                "sha256": _sha256_bytes(evil_zip_bytes),
                                "url": "https://example.invalid/evil.zip",
                            }
                        ],
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    def _fake_download(*, url: str, dest_path: Path, expected_bytes: int, expected_sha256: str, **kwargs):
        data = by_url[url]
        dest_path.write_bytes(data)
        return _sha256_bytes(data)

    monkeypatch.setattr("agronomy_agent.inference.binary_installer._download_verified_archive", _fake_download)

    with pytest.raises(ValueError, match="escaping"):
        install_llama_server_binary(
            app_data_dir=tmp_path / "app-evil-tar",
            manifest_path=manifest_path,
            platform_key="linux-cuda-x64",
        )
    with pytest.raises(ValueError, match="traversal"):
        install_llama_server_binary(
            app_data_dir=tmp_path / "app-evil-zip",
            manifest_path=manifest_path,
            platform_key="win-cuda-x64",
        )


def test_drop_in_gguf_discovery_and_verification(tmp_path: Path) -> None:
    app_data = tmp_path / "app-data"
    models_root = app_data / "models"
    models_root.mkdir(parents=True)
    custom = models_root / "my-local-model.gguf"
    custom.write_bytes(b"GGUF-fake-model-bytes")
    (models_root / "mmproj-F16.gguf").write_bytes(b"mmproj-ignored")
    (models_root / "empty.gguf").write_bytes(b"")

    found = discover_drop_in_ggufs(app_data_dir=app_data)
    assert len(found) == 1
    assert found[0].model_id == "local:my-local-model"
    assert found[0].path == custom.resolve()

    spec = resolve_local_gguf("my-local-model", app_data_dir=app_data)
    assert spec.gguf_path == custom.resolve()
    assert spec.expected_sha256 == _sha256_bytes(b"GGUF-fake-model-bytes")

    with pytest.raises(LocalModelSnapshotUnavailable, match="SHA-256 mismatch"):
        verify_gguf_file(custom, expected_sha256="0" * 64)


def test_build_server_command_interactive_eval_and_gemma4_kv_guard(tmp_path: Path) -> None:
    gguf = tmp_path / "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"
    mmproj = tmp_path / "mmproj-F16.gguf"
    gguf.write_bytes(b"gguf")
    mmproj.write_bytes(b"mmproj")

    spec = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=gguf,
        family="gemma4",
        mmproj_path=mmproj,
        context_size=8192,
    )
    interactive_cmd = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec,
        port=18080,
        api_key="secret-key",
        context_size=8192,
        n_gpu_layers=99,
        parallel_slots=1,
        cache_mode="interactive",
    )
    assert "--jinja" in interactive_cmd
    assert "-fa" in interactive_cmd and interactive_cmd[interactive_cmd.index("-fa") + 1] == "on"
    assert "--reasoning-budget" in interactive_cmd and interactive_cmd[interactive_cmd.index("--reasoning-budget") + 1] == "0"
    assert "--reasoning-format" in interactive_cmd and interactive_cmd[interactive_cmd.index("--reasoning-format") + 1] == "deepseek"
    assert "--cache-reuse" in interactive_cmd
    assert "--no-cache-prompt" not in interactive_cmd
    assert "--mmproj" in interactive_cmd
    assert "-ctk" not in interactive_cmd and "-ctv" not in interactive_cmd

    eval_cmd = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec,
        port=18081,
        api_key="secret-key",
        context_size=65536,
        n_gpu_layers=99,
        parallel_slots=8,
        cache_mode="eval",
        batch_size=2048,
        ubatch_size=512,
    )
    assert "--no-cache-prompt" in eval_cmd
    assert "-sps" in eval_cmd and eval_cmd[eval_cmd.index("-sps") + 1] == "0.0"
    assert "--cache-reuse" not in eval_cmd
    assert "-np" in eval_cmd and eval_cmd[eval_cmd.index("-np") + 1] == "8"
    assert "-b" in eval_cmd and eval_cmd[eval_cmd.index("-b") + 1] == "2048"
    assert "-ub" in eval_cmd and eval_cmd[eval_cmd.index("-ub") + 1] == "512"

    bad_kv_spec = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=gguf,
        family="gemma4",
        kv_cache_type="q8_0",
    )
    with pytest.raises(ValueError, match="f16"):
        build_server_command(
            binary_path=tmp_path / "llama-server",
            model_spec=bad_kv_spec,
            port=18082,
            api_key="secret-key",
            context_size=8192,
            n_gpu_layers=99,
        )


def test_manager_external_override_spawns_zero_sidecar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGRONOMY_LLM_BASE_URL", "http://127.0.0.1:11434/v1/")
    monkeypatch.delenv("AGRONOMY_AGENT_MODEL_BASE_URL", raising=False)
    manager = LlamaServerManager()
    handle = manager.ensure_running(model_spec=None)
    assert handle.is_managed is False
    assert handle.base_url == "http://127.0.0.1:11434/v1"
    assert manager.is_running is False
    ident = manager.runtime_identity()
    assert ident["backend"] == "openai_compatible_http"
    assert ident["status"] == "external_override"


def test_manager_real_subprocess_lifecycle_swap_drain_and_zero_orphans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGRONOMY_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_MODEL_BASE_URL", raising=False)

    fake_bin = _write_fake_llama_server_script(tmp_path / "fake-llama-server", mode="slow_start")
    monkeypatch.setenv("AGRONOMY_LLAMA_SERVER_BIN", str(fake_bin))

    model_a = tmp_path / "model-a.gguf"
    model_b = tmp_path / "model-b.gguf"
    model_a.write_bytes(b"GGUF-model-A")
    model_b.write_bytes(b"GGUF-model-B")

    spec_a = LlamaServerModelSpec(
        model_id="model-a",
        gguf_path=model_a,
        expected_sha256=_sha256_bytes(b"GGUF-model-A"),
        expected_bytes=len(b"GGUF-model-A"),
    )
    spec_b = LlamaServerModelSpec(
        model_id="model-b",
        gguf_path=model_b,
        expected_sha256=_sha256_bytes(b"GGUF-model-B"),
        expected_bytes=len(b"GGUF-model-B"),
    )

    with LlamaServerManager(startup_timeout_seconds=10.0, health_poll_interval_seconds=0.05) as manager:
        handle_a = manager.ensure_running(spec_a, context_size=4096, cache_mode="interactive")
        assert handle_a.is_managed is True
        assert handle_a.pid is not None
        assert handle_a.api_key is not None and len(handle_a.api_key) >= 24

        # Fast-path re-entry reuses identical running process.
        handle_a_again = manager.ensure_running(spec_a, context_size=4096, cache_mode="interactive")
        assert handle_a_again.pid == handle_a.pid
        assert handle_a_again.port == handle_a.port

        ident_a = manager.runtime_identity()
        assert ident_a["backend"] == "llama_server_local"
        assert ident_a["status"] == "ready"
        assert ident_a["gguf_sha256"] == spec_a.expected_sha256
        assert ident_a["kv_cache_type"] == "f16"

        # Hold an active turn while triggering a model swap; swap must drain cleanly first.
        turn_released = threading.Event()
        swap_finished = threading.Event()
        swapped_handle: list = []

        def _do_swap() -> None:
            swapped_handle.append(manager.ensure_running(spec_b, context_size=4096, cache_mode="eval"))
            swap_finished.set()

        with manager.acquire_turn():
            t = threading.Thread(target=_do_swap)
            t.start()
            time.sleep(0.15)
            assert not swap_finished.is_set()
            turn_released.set()

        t.join(timeout=10.0)
        assert swap_finished.is_set()
        handle_b = swapped_handle[0]
        assert handle_b.pid != handle_a.pid

        # Old PID must be completely gone (zero orphan).
        with pytest.raises(ProcessLookupError):
            os.kill(handle_a.pid, 0)

        ident_b = manager.runtime_identity()
        assert ident_b["model_id"] == "model-b"
        assert ident_b["gguf_sha256"] == spec_b.expected_sha256
        assert ident_b["cache_mode"] == "eval"
        pid_b = handle_b.pid

    # Context exit called stop(); child B must also be completely gone.
    assert pid_b is not None
    with pytest.raises(ProcessLookupError):
        os.kill(pid_b, 0)


def test_manager_early_exit_reports_stderr_tail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGRONOMY_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_MODEL_BASE_URL", raising=False)

    crash_bin = _write_fake_llama_server_script(tmp_path / "crash-llama-server", mode="crash_early")
    monkeypatch.setenv("AGRONOMY_LLAMA_SERVER_BIN", str(crash_bin))

    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF-bytes")
    spec = LlamaServerModelSpec(model_id="crash-test", gguf_path=model)

    with LlamaServerManager(startup_timeout_seconds=5.0, health_poll_interval_seconds=0.05) as manager:
        with pytest.raises(RuntimeError, match="simulated invalid gguf header"):
            manager.ensure_running(spec)
        assert manager.is_running is False

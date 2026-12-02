"""Unit tests for Gemma 4 Multi-Token Prediction (MTP) drafter support."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import textwrap
from typing import Any

import pytest
import yaml

from agronomy_agent.inference import (
    DEFAULT_MODEL_CATALOG,
    LlamaServerManager,
    LlamaServerModelSpec,
    MtpDraftSpec,
    build_server_command,
    catalog_mtp_draft_local_path,
    discover_drop_in_ggufs,
    download_catalog_model,
    find_catalog_model,
    is_mtp_draft_active,
    load_model_catalog,
    resolve_local_gguf,
)
from agronomy_agent.inference.binary_installer import VerifiedBinary
from agronomy_agent.model_assets import pinned_model_assets, resolve_catalog_or_dropin_model
from agronomy_agent.model_errors import LocalModelSnapshotUnavailable
from agronomy_agent.model_identity import model_identity_contract
from agronomy_agent.release_eval_executor import _build_eval_llama_generator
from agronomy_agent.release_eval_runner import _write_llama_server_identity_receipts
from agronomy_agent.server.services import model_installation
from agronomy_agent.server.services.chat_service import _build_llm_generator
from scripts.download_model import build_parser as build_download_parser, download_model
from scripts.write_model_host_identity import _gguf_artifact_manifest, build_receipt

ROOT = Path(__file__).resolve().parents[1]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_fake_catalog(tmp_path: Path, *, main_bytes: bytes, mtp_bytes: bytes, mmproj_bytes: bytes | None = None) -> Path:
    mmproj_entry = None
    if mmproj_bytes is not None:
        mmproj_entry = {
            "filename": "mmproj-F16.gguf",
            "bytes": len(mmproj_bytes),
            "sha256": _sha256_bytes(mmproj_bytes),
            "optional": True,
        }
    catalog = {
        "schema_version": "open_agronomy_agent.model_catalog.v1",
        "verified_at_utc": "2026-12-01T00:00:00Z",
        "verification_source": "unit_test",
        "default_model_id": "gemma-4-e2b-it",
        "drop_in_models_subdir": "models",
        "models": [
            {
                "model_id": "gemma-4-e2b-it",
                "label": "Gemma 4 E2B Test",
                "family": "gemma4",
                "role": "active_release",
                "quality_gate": "open_agronomy_system_interface_v2",
                "license": "apache-2.0",
                "gated": False,
                "repo_id": "unsloth/gemma-4-E2B-it-qat-GGUF",
                "revision": "66a399f68ddd113b06dff02fca9523e55465d11d",
                "quantization": "UD-Q4_K_XL (QAT)",
                "filename": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
                "bytes": len(main_bytes),
                "sha256": _sha256_bytes(main_bytes),
                "mmproj": mmproj_entry,
                "mtp_draft": {
                    "filename": "mtp-gemma-4-E2B-it.gguf",
                    "bytes": len(mtp_bytes),
                    "sha256": _sha256_bytes(mtp_bytes),
                    "draft_n_max": 3,
                    "optional": True,
                },
                "recommended_min_ram_gb": 8,
            },
            {
                "model_id": "qwen-3-4b",
                "label": "Qwen 3 4B Test",
                "family": "qwen3",
                "role": "community_optional",
                "quality_gate": "uncalibrated_custom",
                "license": "apache-2.0",
                "gated": False,
                "repo_id": "Qwen/Qwen3-4B-GGUF",
                "revision": "bc640142c66e1fdd12af0bd68f40445458f3869b",
                "quantization": "Q4_K_M",
                "filename": "Qwen3-4B-Q4_K_M.gguf",
                "bytes": len(main_bytes),
                "sha256": _sha256_bytes(main_bytes),
                "mmproj": None,
                "mtp_draft": None,
                "recommended_min_ram_gb": 8,
            },
        ],
    }
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    return path


def _write_fake_llama_server_script(tmp_path: Path, args_log: Path) -> Path:
    script = tmp_path / "fake-llama-server"
    script.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import http.server
            import json
            import signal
            import sys
            from pathlib import Path

            argv = sys.argv[1:]
            Path({str(args_log)!r}).write_text(json.dumps(argv), encoding="utf-8")
            port = int(argv[argv.index("--port") + 1])
            api_key = argv[argv.index("--api-key") + 1]

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.headers.get("Authorization") != f"Bearer {{api_key}}":
                        self.send_response(401)
                        self.end_headers()
                        return
                    if self.path == "/health":
                        body = json.dumps({{"status": "ok"}}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_response(404)
                    self.end_headers()

                def log_message(self, format, *args):
                    pass

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)

            def _stop(signum, frame):
                raise SystemExit(0)

            signal.signal(signal.SIGTERM, _stop)
            signal.signal(signal.SIGINT, _stop)
            try:
                httpd.serve_forever(poll_interval=0.05)
            except SystemExit:
                pass
            """
        ),
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    return script


def test_pinned_catalog_defines_verified_gemma4_mtp_draft_specs(tmp_path: Path) -> None:
    _, models = load_model_catalog(DEFAULT_MODEL_CATALOG)
    by_id = {m.model_id: m for m in models}

    e2b = by_id["gemma-4-e2b-it"]
    assert isinstance(e2b.mtp_draft, MtpDraftSpec)
    assert e2b.mtp_draft.filename == "mtp-gemma-4-E2B-it.gguf"
    assert e2b.mtp_draft.bytes == 59235648
    assert e2b.mtp_draft.sha256 == "586f2460b909008640981ec34060aa864e03c144fbabfb3173c4335087e4aae0"
    assert e2b.mtp_draft.draft_n_max == 3
    assert e2b.mtp_draft.optional is True
    assert catalog_mtp_draft_local_path(e2b, app_data_dir=tmp_path) == (
        tmp_path / "models" / "gemma-4-e2b-it" / "mtp-gemma-4-E2B-it.gguf"
    )

    e4b = by_id["gemma-4-e4b-it"]
    assert isinstance(e4b.mtp_draft, MtpDraftSpec)
    assert e4b.mtp_draft.filename == "mtp-gemma-4-E4B-it.gguf"
    assert e4b.mtp_draft.bytes == 59678016
    assert e4b.mtp_draft.sha256 == "423074e537504b4f9ec5eafed5c639fac82c96631626efccacdd3c4039b20605"
    assert e4b.mtp_draft.draft_n_max == 3
    assert e4b.mtp_draft.optional is True
    assert catalog_mtp_draft_local_path(e4b, app_data_dir=tmp_path) == (
        tmp_path / "models" / "gemma-4-e4b-it" / "mtp-gemma-4-E4B-it.gguf"
    )

    assert by_id["qwen-3-4b"].mtp_draft is None
    assert catalog_mtp_draft_local_path(by_id["qwen-3-4b"], app_data_dir=tmp_path) is None
    assert by_id["llama-3.1-8b-instruct"].mtp_draft is None

    # Default model.yaml and model_gemma4_e4b.yaml enable MTP with draft_n_max=3
    for rel in ("configs/model.yaml", "configs/model_gemma4_e4b.yaml"):
        cfg = yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))
        assert cfg["mtp_draft_enabled"] is True
        assert cfg["mtp_draft_n_max"] == 3

    # pinned_model_assets mirrors include_mmproj cleanly
    base_assets = pinned_model_assets("gemma-4-e2b-it")
    assert len(base_assets) == 1
    with_mtp = pinned_model_assets("gemma-4-e2b-it", include_mtp_draft=True)
    assert len(with_mtp) == 2
    assert with_mtp[1].name == "mtp-gemma-4-E2B-it.gguf"
    assert with_mtp[1].size == 59235648
    assert with_mtp[1].sha256 == e2b.mtp_draft.sha256


def test_resolve_local_gguf_mtp_graceful_fallback_and_verification(tmp_path: Path) -> None:
    main_bytes = b"GGUF-main-weights"
    mtp_bytes = b"GGUF-mtp-drafter"
    catalog_path = _write_fake_catalog(tmp_path, main_bytes=main_bytes, mtp_bytes=mtp_bytes)
    app_data = tmp_path / "app-data"
    model_dir = app_data / "models" / "gemma-4-e2b-it"
    model_dir.mkdir(parents=True)
    (model_dir / "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf").write_bytes(main_bytes)

    # Absent MTP GGUF degrades gracefully to vanilla when require_mtp_draft=False
    vanilla_spec = resolve_local_gguf(
        "gemma-4-e2b-it",
        app_data_dir=app_data,
        catalog_path=catalog_path,
        use_mtp_draft=True,
        require_mtp_draft=False,
    )
    assert vanilla_spec.mtp_draft_path is None
    assert vanilla_spec.mtp_draft_expected_sha256 is None

    # Missing MTP GGUF fails closed when require_mtp_draft=True
    with pytest.raises(LocalModelSnapshotUnavailable, match="Required MTP draft file"):
        resolve_local_gguf(
            "gemma-4-e2b-it",
            app_data_dir=app_data,
            catalog_path=catalog_path,
            require_mtp_draft=True,
        )

    # Corrupt MTP GGUF fails closed on SHA/size verification
    mtp_file = model_dir / "mtp-gemma-4-E2B-it.gguf"
    mtp_file.write_bytes(b"corrupt-mtp")
    with pytest.raises(LocalModelSnapshotUnavailable, match="mismatch"):
        resolve_local_gguf(
            "gemma-4-e2b-it",
            app_data_dir=app_data,
            catalog_path=catalog_path,
            use_mtp_draft=True,
        )

    # Verified MTP GGUF attaches cleanly when use_mtp_draft=True
    mtp_file.write_bytes(mtp_bytes)
    mtp_spec = resolve_local_gguf(
        "gemma-4-e2b-it",
        app_data_dir=app_data,
        catalog_path=catalog_path,
        use_mtp_draft=True,
        mtp_draft_n_max=4,
    )
    assert mtp_spec.mtp_draft_path == mtp_file.resolve()
    assert mtp_spec.mtp_draft_expected_sha256 == _sha256_bytes(mtp_bytes)
    assert mtp_spec.mtp_draft_expected_bytes == len(mtp_bytes)
    assert mtp_spec.mtp_draft_n_max == 4

    # Explicitly disabling MTP skips attachment even when present on disk
    disabled_spec = resolve_local_gguf(
        "gemma-4-e2b-it",
        app_data_dir=app_data,
        catalog_path=catalog_path,
        use_mtp_draft=False,
    )
    assert disabled_spec.mtp_draft_path is None

    # Drop-in discovery ignores mtp-*.gguf files
    (app_data / "models" / "mtp-gemma-4-E2B-it.gguf").write_bytes(mtp_bytes)
    assert discover_drop_in_ggufs(app_data_dir=app_data, catalog_path=catalog_path) == ()


def test_download_catalog_model_and_cli_mtp_default_and_opt_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main_bytes = b"GGUF-main-download"
    mtp_bytes = b"GGUF-mtp-download"
    catalog_path = _write_fake_catalog(tmp_path, main_bytes=main_bytes, mtp_bytes=mtp_bytes)
    downloaded_files: list[str] = []

    def fake_hf_download(*, repo_id: str, filename: str, revision: str, local_dir: str, token: bool) -> str:
        assert token is False
        downloaded_files.append(filename)
        dest = Path(local_dir) / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(main_bytes if filename.startswith("gemma-4") else mtp_bytes)
        return str(dest)

    monkeypatch.setattr("huggingface_hub.hf_hub_download", fake_hf_download)

    # Default downloads both main GGUF and MTP drafter GGUF
    app_data_default = tmp_path / "app-default"
    spec = download_catalog_model(
        "gemma-4-e2b-it",
        app_data_dir=app_data_default,
        catalog_path=catalog_path,
    )
    assert downloaded_files == [
        "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
        "mtp-gemma-4-E2B-it.gguf",
    ]
    assert spec.mtp_draft_path is not None and spec.mtp_draft_path.is_file()
    assert spec.mtp_draft_expected_sha256 == _sha256_bytes(mtp_bytes)

    # CLI --model-id with --no-mtp-draft opts out of MTP download
    downloaded_files.clear()
    app_data_optout = tmp_path / "app-optout"
    parser = build_download_parser()
    args = parser.parse_args(
        [
            "--model-id",
            "gemma-4-e2b-it",
            "--app-data-dir",
            str(app_data_optout),
            "--catalog",
            str(catalog_path),
            "--skip-binary",
            "--no-mtp-draft",
        ]
    )
    payload = download_model(args)
    assert downloaded_files == ["gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"]
    assert payload["mtp_draft_path"] is None
    assert payload["mtp_draft_sha256"] is None

    # model_installation._required_download_bytes accounts for missing MTP bytes
    monkeypatch.setattr(
        model_installation,
        "resolve_llama_server_binary",
        lambda **_kwargs: VerifiedBinary(
            path=tmp_path / "llama-server",
            sha256="b" * 64,
            release_tag="b12774",
            platform_key="macos-arm64",
            gpu_backend="metal",
            default_n_gpu_layers=99,
            source="managed_release",
        ),
    )
    required = model_installation._required_download_bytes(
        "gemma-4-e2b-it",
        app_data_dir=app_data_optout,
        catalog_path=catalog_path,
        releases_manifest_path=tmp_path / "missing-releases.json",
        include_mmproj=False,
        include_mtp_draft=True,
    )
    assert required == len(mtp_bytes)
    required_no_mtp = model_installation._required_download_bytes(
        "gemma-4-e2b-it",
        app_data_dir=app_data_optout,
        catalog_path=catalog_path,
        releases_manifest_path=tmp_path / "missing-releases.json",
        include_mmproj=False,
        include_mtp_draft=False,
    )
    assert required_no_mtp == 0


def test_build_server_command_mtp_launch_safety_guards(tmp_path: Path) -> None:
    gguf = tmp_path / "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"
    mtp = tmp_path / "mtp-gemma-4-E2B-it.gguf"
    mmproj = tmp_path / "mmproj-F16.gguf"
    gguf.write_bytes(b"gguf-bytes")
    mtp.write_bytes(b"mtp-bytes")
    mmproj.write_bytes(b"mmproj-bytes")

    spec_mtp = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=gguf,
        family="gemma4",
        mtp_draft_path=mtp,
        mtp_draft_expected_sha256=_sha256_bytes(b"mtp-bytes"),
        mtp_draft_expected_bytes=len(b"mtp-bytes"),
        mtp_draft_n_max=3,
    )

    # 1. Interactive -np 1 activates MTP
    assert is_mtp_draft_active(spec_mtp, cache_mode="interactive", parallel_slots=1) is True
    cmd_interactive = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec_mtp,
        port=18080,
        api_key="secret",
        context_size=8192,
        n_gpu_layers=99,
        parallel_slots=1,
        cache_mode="interactive",
    )
    assert cmd_interactive[cmd_interactive.index("-md") + 1] == str(mtp)
    assert cmd_interactive[cmd_interactive.index("--spec-type") + 1] == "draft-mtp"
    assert cmd_interactive[cmd_interactive.index("--spec-draft-n-max") + 1] == "3"

    # 2. Auto-suppressed when mmproj is present (upstream llama.cpp#31302)
    spec_both = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=gguf,
        family="gemma4",
        mmproj_path=mmproj,
        mtp_draft_path=mtp,
        mtp_draft_expected_sha256=_sha256_bytes(b"mtp-bytes"),
        mtp_draft_expected_bytes=len(b"mtp-bytes"),
        mtp_draft_n_max=3,
    )
    assert is_mtp_draft_active(spec_both, cache_mode="interactive", parallel_slots=1) is False
    assert is_mtp_draft_active(spec_both, cache_mode="eval", parallel_slots=1, allow_mtp_in_eval=True) is False
    cmd_mmproj = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec_both,
        port=18081,
        api_key="secret",
        context_size=8192,
        n_gpu_layers=99,
        parallel_slots=1,
        cache_mode="interactive",
    )
    assert "--mmproj" in cmd_mmproj
    assert "-md" not in cmd_mmproj
    assert "--spec-type" not in cmd_mmproj

    # 3. Auto-suppressed in eval mode by default (allow_mtp_in_eval=False)
    assert is_mtp_draft_active(spec_mtp, cache_mode="eval", parallel_slots=1) is False
    cmd_eval_default = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec_mtp,
        port=18082,
        api_key="secret",
        context_size=8192,
        n_gpu_layers=99,
        parallel_slots=1,
        cache_mode="eval",
    )
    assert "-md" not in cmd_eval_default
    assert "--no-cache-prompt" in cmd_eval_default

    # 4. Opt-in eval mode with allow_mtp_in_eval=True activates MTP
    assert is_mtp_draft_active(spec_mtp, cache_mode="eval", parallel_slots=1, allow_mtp_in_eval=True) is True
    cmd_eval_optin = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec_mtp,
        port=18083,
        api_key="secret",
        context_size=8192,
        n_gpu_layers=99,
        parallel_slots=1,
        cache_mode="eval",
        allow_mtp_in_eval=True,
    )
    assert cmd_eval_optin[cmd_eval_optin.index("-md") + 1] == str(mtp)
    assert cmd_eval_optin[cmd_eval_optin.index("--spec-type") + 1] == "draft-mtp"
    assert "--no-cache-prompt" in cmd_eval_optin

    # 5. Auto-suppressed in interactive mode when parallel_slots > 1
    assert is_mtp_draft_active(spec_mtp, cache_mode="interactive", parallel_slots=2) is False
    cmd_interactive_np2 = build_server_command(
        binary_path=tmp_path / "llama-server",
        model_spec=spec_mtp,
        port=18084,
        api_key="secret",
        context_size=16384,
        n_gpu_layers=99,
        parallel_slots=2,
        cache_mode="interactive",
    )
    assert "-md" not in cmd_interactive_np2

    # 6. Tampered MTP file fails verification inside build_server_command when active
    bad_mtp_spec = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=gguf,
        family="gemma4",
        mtp_draft_path=mtp,
        mtp_draft_expected_sha256="0" * 64,
        mtp_draft_expected_bytes=len(b"mtp-bytes"),
        mtp_draft_n_max=3,
    )
    with pytest.raises(LocalModelSnapshotUnavailable, match="SHA-256 mismatch"):
        build_server_command(
            binary_path=tmp_path / "llama-server",
            model_spec=bad_mtp_spec,
            port=18085,
            api_key="secret",
            context_size=8192,
            n_gpu_layers=99,
            parallel_slots=1,
            cache_mode="interactive",
        )


def test_llama_server_manager_mtp_fingerprint_and_runtime_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGRONOMY_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_MODEL_BASE_URL", raising=False)

    args_log = tmp_path / "argv.json"
    fake_bin_path = _write_fake_llama_server_script(tmp_path, args_log)
    fake_bin = VerifiedBinary(
        path=fake_bin_path,
        sha256=_sha256_bytes(fake_bin_path.read_bytes()),
        release_tag="b12774",
        platform_key="macos-arm64",
        gpu_backend="metal",
        default_n_gpu_layers=99,
        source="managed_release",
    )
    monkeypatch.setattr(
        "agronomy_agent.inference.llama_server_manager.resolve_llama_server_binary",
        lambda **_kwargs: fake_bin,
    )

    gguf = tmp_path / "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"
    mtp = tmp_path / "mtp-gemma-4-E2B-it.gguf"
    gguf.write_bytes(b"gguf-content")
    mtp.write_bytes(b"mtp-content")
    mtp_sha = _sha256_bytes(b"mtp-content")

    spec = LlamaServerModelSpec(
        model_id="gemma-4-e2b-it",
        gguf_path=gguf,
        expected_sha256=_sha256_bytes(b"gguf-content"),
        expected_bytes=len(b"gguf-content"),
        model_revision="66a399f68ddd113b06dff02fca9523e55465d11d",
        family="gemma4",
        mtp_draft_path=mtp,
        mtp_draft_expected_sha256=mtp_sha,
        mtp_draft_expected_bytes=len(b"mtp-content"),
        mtp_draft_n_max=3,
    )

    with LlamaServerManager(startup_timeout_seconds=10.0, health_poll_interval_seconds=0.05) as manager:
        # Interactive -np 1 activates MTP
        h1 = manager.ensure_running(spec, context_size=4096, cache_mode="interactive", parallel_slots=1)
        ident1 = manager.runtime_identity()
        argv1 = json.loads(args_log.read_text(encoding="utf-8"))
        assert "-md" in argv1
        assert "--spec-type" in argv1 and argv1[argv1.index("--spec-type") + 1] == "draft-mtp"
        assert "--spec-draft-n-max" in argv1 and argv1[argv1.index("--spec-draft-n-max") + 1] == "3"
        assert ident1["mtp_draft_active"] is True
        assert ident1["mtp_draft_sha256"] == mtp_sha
        assert ident1["mtp_draft_n_max"] == 3
        assert ident1["mtp_draft_path"] is not None

        # Identical launch reuses running process
        h1_reuse = manager.ensure_running(spec, context_size=4096, cache_mode="interactive", parallel_slots=1)
        assert h1_reuse.pid == h1.pid

        # Switching to eval mode (default allow_mtp_in_eval=False) restarts without MTP
        h2 = manager.ensure_running(spec, context_size=4096, cache_mode="eval", parallel_slots=1)
        assert h2.pid != h1.pid
        ident2 = manager.runtime_identity()
        argv2 = json.loads(args_log.read_text(encoding="utf-8"))
        assert "-md" not in argv2
        assert ident2["mtp_draft_active"] is False
        assert ident2["mtp_draft_sha256"] is None
        assert ident2["mtp_draft_path"] is None
        assert ident2["mtp_draft_n_max"] is None

        # Switching to eval mode with allow_mtp_in_eval=True restarts WITH MTP
        h3 = manager.ensure_running(
            spec, context_size=4096, cache_mode="eval", parallel_slots=1, allow_mtp_in_eval=True
        )
        assert h3.pid != h2.pid
        ident3 = manager.runtime_identity()
        argv3 = json.loads(args_log.read_text(encoding="utf-8"))
        assert "-md" in argv3
        assert ident3["mtp_draft_active"] is True
        assert ident3["mtp_draft_sha256"] == mtp_sha
        assert ident3["mtp_draft_n_max"] == 3


def test_mtp_identity_propagation_across_receipts_and_services(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effective_dir = tmp_path / "effective"
    effective_dir.mkdir()
    model_cfg_path = effective_dir / "model-trial-001.yaml"
    model_cfg_path.write_text(
        yaml.safe_dump(
            {
                "model_id": "gemma-4-e2b-it",
                "serving_model_id": "gemma-4-e2b-it",
                "model_revision": "66a399f68ddd113b06dff02fca9523e55465d11d",
                "mtp_draft_enabled": True,
                "mtp_draft_n_max": 3,
            }
        ),
        encoding="utf-8",
    )

    mtp_sha = "586f2460b909008640981ec34060aa864e03c144fbabfb3173c4335087e4aae0"
    runtime_ident = {
        "schema_version": "open_agronomy_agent.llama_server_runtime_identity.v1",
        "status": "ready",
        "backend": "llama_server_local",
        "managed": True,
        "model_id": "gemma-4-e2b-it",
        "model_revision": "66a399f68ddd113b06dff02fca9523e55465d11d",
        "port": 18080,
        "pid": 12345,
        "server_command_sha256": "c" * 64,
        "gguf_sha256": "e531007218dfab990486a5de7676a6932d6ea8dea233d1f698d7c21cf8a16889",
        "gguf_path": "models/gemma-4-e2b-it/gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
        "gguf_filename": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
        "mmproj_sha256": None,
        "mtp_draft_path": "models/gemma-4-e2b-it/mtp-gemma-4-E2B-it.gguf",
        "mtp_draft_sha256": mtp_sha,
        "mtp_draft_n_max": 3,
        "mtp_draft_active": True,
        "binary_sha256": "d" * 64,
        "binary_path": "bin/llama-server",
        "binary_source": "managed_release",
        "release_tag": "b12774",
        "platform_key": "macos-arm64",
        "gpu_backend": "metal",
        "context_size": 8192,
        "n_gpu_layers": 99,
        "parallel_slots": 1,
        "cache_mode": "eval",
        "kv_cache_type": "f16",
        "flash_attention": True,
        "parametric_adaptation": {"mode": "base_only", "adapter_path": None},
    }

    receipts = _write_llama_server_identity_receipts(
        runtime_identity=runtime_ident,
        effective_dir=effective_dir,
        trials=1,
        model_id="gemma-4-e2b-it",
        model_revision="66a399f68ddd113b06dff02fca9523e55465d11d",
        receipt_dir=tmp_path / "receipts",
    )
    receipt_path = receipts["trial-001"]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["mtp_draft_active"] is True
    assert receipt["mtp_draft_sha256"] == mtp_sha
    assert receipt["mtp_draft_n_max"] == 3
    assert receipt["model_artifact_file_count"] == 2

    # model_identity_contract propagates mtp_draft_* fields from receipt
    contract = model_identity_contract(
        model_id="gemma-4-e2b-it",
        model_revision="66a399f68ddd113b06dff02fca9523e55465d11d",
        backend="llama_server_local",
        model_config_path=model_cfg_path,
        request_model_id="gemma-4-e2b-it",
        endpoint="http://127.0.0.1:18080/v1/chat/completions",
        receipt_path=receipt_path,
        identity_required=True,
    )
    assert contract["status"] == "verified_runtime_receipt"
    assert contract["runtime"]["mtp_draft_active"] is True
    assert contract["runtime"]["mtp_draft_sha256"] == mtp_sha
    assert contract["runtime"]["mtp_draft_n_max"] == 3

    # _build_eval_llama_generator propagates mtp_draft_* from receipt under external URL
    monkeypatch.setenv("AGRONOMY_LLM_BASE_URL", "http://127.0.0.1:18080/v1")
    gen, mgr = _build_eval_llama_generator(
        model_id="gemma-4-e2b-it",
        config=yaml.safe_load(model_cfg_path.read_text(encoding="utf-8")),
        model_config_path=model_cfg_path,
        max_tokens=256,
        parallel_slots=1,
        runtime_receipt_path=str(receipt_path),
        runtime_receipt=receipt,
    )
    assert mgr is None
    assert gen.model_identity["runtime"]["mtp_draft_active"] is True
    assert gen.model_identity["runtime"]["mtp_draft_sha256"] == mtp_sha
    gen.close()

    # write_model_host_identity records mtp_draft_gguf when -md is in server_command
    gguf_file = tmp_path / "gemma.gguf"
    mtp_file = tmp_path / "mtp.gguf"
    bin_file = tmp_path / "llama-server"
    gguf_file.write_bytes(b"g")
    mtp_file.write_bytes(b"m")
    bin_file.write_bytes(b"b")
    manifest = _gguf_artifact_manifest(
        gguf_path=gguf_file,
        binary_path=bin_file,
        mtp_draft_path=mtp_file,
        mtp_draft_active=True,
    )
    assert manifest["mtp_draft_active"] is True
    assert manifest["mtp_draft_sha256"] == _sha256_bytes(b"m")
    assert manifest["model_artifact_file_count"] == 3

    # chat_service._build_llm_generator forwards mtp_draft_enabled and mtp_draft_n_max
    monkeypatch.delenv("AGRONOMY_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_MODEL_BASE_URL", raising=False)
    captured_resolve: dict[str, Any] = {}

    def fake_resolve(model_id: str, **kwargs: Any) -> LlamaServerModelSpec:
        captured_resolve.update(kwargs)
        return LlamaServerModelSpec(model_id=model_id, gguf_path=gguf_file, family="gemma4")

    monkeypatch.setattr(
        "agronomy_agent.server.services.chat_service.resolve_catalog_or_dropin_model",
        fake_resolve,
    )
    gen2 = _build_llm_generator(
        "gemma-4-e2b-it",
        {
            "model_id": "gemma-4-e2b-it",
            "mtp_draft_enabled": False,
            "mtp_draft_n_max": 2,
        },
    )
    assert captured_resolve["use_mtp_draft"] is False
    assert captured_resolve["mtp_draft_n_max"] == 2
    gen2.close()


def test_run_release_evaluation_cli_mtp_draft_flag_defaults_false(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import subprocess

    proc_default = subprocess.run(
        [sys.executable, str(ROOT / "scripts/run_release_evaluation.py"), "--profile", "ci", "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    plan_default = json.loads(proc_default.stdout)
    assert "allow_mtp_in_eval" not in plan_default["execution_policy"]

    proc_mtp = subprocess.run(
        [sys.executable, str(ROOT / "scripts/run_release_evaluation.py"), "--profile", "ci", "--dry-run", "--mtp-draft"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    plan_mtp = json.loads(proc_mtp.stdout)
    assert plan_mtp["execution_policy"]["allow_mtp_in_eval"] is True

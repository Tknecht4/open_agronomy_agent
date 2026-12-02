#!/usr/bin/env python3
"""Write an atomic identity receipt for the native llama-server GGUF model host."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shlex
from pathlib import Path
from typing import Any

import yaml

from agronomy_agent.inference import resolve_llama_server_binary, sha256_file_verified
from agronomy_agent.model_assets import resolve_catalog_or_dropin_model
from agronomy_agent.model_identity import (
    MODEL_HOST_IDENTITY_SCHEMA,
    minimized_path_reference,
    sha256_path,
)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _gguf_artifact_manifest(
    *,
    gguf_path: Path,
    binary_path: Path | None = None,
    mmproj_path: Path | None = None,
    mtp_draft_path: Path | None = None,
    mtp_draft_active: bool = False,
) -> dict[str, Any]:
    resolved_gguf = gguf_path.resolve(strict=True)
    if not resolved_gguf.is_file():
        raise FileNotFoundError(f"GGUF model file is missing: {resolved_gguf}")
    gguf_sha = sha256_file_verified(resolved_gguf)
    files: list[dict[str, Any]] = [
        {
            "role": "model_gguf",
            "path": resolved_gguf.name,
            "bytes": resolved_gguf.stat().st_size,
            "sha256": gguf_sha,
        }
    ]
    mmproj_sha: str | None = None
    if mmproj_path is not None and mmproj_path.is_file():
        resolved_mmproj = mmproj_path.resolve(strict=True)
        mmproj_sha = sha256_file_verified(resolved_mmproj)
        files.append(
            {
                "role": "mmproj_gguf",
                "path": resolved_mmproj.name,
                "bytes": resolved_mmproj.stat().st_size,
                "sha256": mmproj_sha,
            }
        )
    mtp_draft_sha: str | None = None
    resolved_mtp: Path | None = None
    if mtp_draft_active and mtp_draft_path is not None and mtp_draft_path.is_file():
        resolved_mtp = mtp_draft_path.resolve(strict=True)
        mtp_draft_sha = sha256_file_verified(resolved_mtp)
        files.append(
            {
                "role": "mtp_draft_gguf",
                "path": resolved_mtp.name,
                "bytes": resolved_mtp.stat().st_size,
                "sha256": mtp_draft_sha,
            }
        )
    binary_sha: str | None = None
    resolved_binary: Path | None = None
    if binary_path is not None:
        resolved_binary = binary_path.resolve(strict=True)
        if not resolved_binary.is_file():
            raise FileNotFoundError(f"llama-server binary is missing: {resolved_binary}")
        binary_sha = sha256_file_verified(resolved_binary)
        files.append(
            {
                "role": "llama_server_binary",
                "path": resolved_binary.name,
                "bytes": resolved_binary.stat().st_size,
                "sha256": binary_sha,
            }
        )
    canonical = json.dumps(files, sort_keys=True, separators=(",", ":"))
    payload: dict[str, Any] = {
        "model_artifact_manifest_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "model_artifact_file_count": len(files),
        "model_artifact_bytes": sum(int(item["bytes"]) for item in files),
        "gguf_filename": resolved_gguf.name,
        "gguf_path": minimized_path_reference(resolved_gguf),
        "gguf_sha256": gguf_sha,
        "mtp_draft_active": bool(mtp_draft_active and mtp_draft_sha is not None),
    }
    if mmproj_sha is not None and mmproj_path is not None:
        payload["mmproj_path"] = minimized_path_reference(mmproj_path)
        payload["mmproj_sha256"] = mmproj_sha
    if mtp_draft_sha is not None and resolved_mtp is not None:
        payload["mtp_draft_path"] = minimized_path_reference(resolved_mtp)
        payload["mtp_draft_sha256"] = mtp_draft_sha
    if binary_sha is not None and resolved_binary is not None:
        payload["binary_path"] = minimized_path_reference(resolved_binary)
        payload["binary_sha256"] = binary_sha
    return payload


def build_receipt(args: argparse.Namespace) -> dict[str, Any]:
    config_path = Path(args.model_config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    configured_id = str(config.get("serving_model_id") or config.get("model_id") or "")
    if configured_id != args.model_id:
        raise ValueError(
            f"model host ID {args.model_id} does not match serving model {configured_id} "
            f"in {minimized_path_reference(config_path)}"
        )
    revision = str(args.model_revision or config.get("model_revision") or "").strip()
    if not revision:
        raise ValueError("model revision is required for a verified model-host receipt")

    mmproj_path: Path | None = None
    mtp_draft_path: Path | None = None
    if getattr(args, "gguf_path", None):
        gguf_path = Path(args.gguf_path).expanduser().resolve()
    else:
        spec = resolve_catalog_or_dropin_model(
            args.model_id,
            revision=revision,
            app_data_dir=getattr(args, "app_data_dir", None),
        )
        gguf_path = spec.gguf_path
        mmproj_path = spec.mmproj_path
        mtp_draft_path = spec.mtp_draft_path

    if getattr(args, "mtp_draft_path", None):
        mtp_draft_path = Path(args.mtp_draft_path).expanduser().resolve()

    if getattr(args, "binary_path", None):
        binary_path: Path | None = Path(args.binary_path).expanduser().resolve()
    else:
        binary_path = resolve_llama_server_binary(
            app_data_dir=getattr(args, "app_data_dir", None)
        ).path

    command = str(args.server_command).strip()
    if not command:
        raise ValueError("server command is required")
    command_tokens = shlex.split(command)
    mtp_in_command = any(
        token in {"-md", "--model-draft"} or token.startswith("--model-draft=")
        for token in command_tokens
    )
    artifact = _gguf_artifact_manifest(
        gguf_path=gguf_path,
        binary_path=binary_path,
        mmproj_path=mmproj_path,
        mtp_draft_path=mtp_draft_path,
        mtp_draft_active=bool(mtp_in_command and mtp_draft_path is not None),
    )
    adapter_config_keys = {
        "adapter",
        "adapters",
        "adapter_path",
        "lora",
        "lora_adapter",
        "lora_adapter_path",
    }
    configured_adapter_keys = sorted(adapter_config_keys.intersection(config))
    if configured_adapter_keys:
        raise ValueError(
            "global model config requests parametric adaptation: "
            + ", ".join(configured_adapter_keys)
        )
    adapter_flags = {"--adapter-path", "--adapter_path", "--adapter", "--lora", "--lora-scaled"}
    adapter_arguments = [
        token
        for token in command_tokens
        if token in adapter_flags
        or any(token.startswith(flag + "=") for flag in adapter_flags)
    ]
    if adapter_arguments:
        raise ValueError(
            "global model server command requests an adapter: "
            + ", ".join(adapter_arguments)
        )
    return {
        "schema_version": MODEL_HOST_IDENTITY_SCHEMA,
        "status": "ready",
        "backend": "llama_server_local",
        "created_at": _now(),
        "model_id": args.model_id,
        "model_revision": revision,
        "paths_minimized": True,
        "model_config_path": minimized_path_reference(config_path),
        "model_config_sha256": sha256_path(config_path),
        "server_command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest(),
        "parametric_adaptation": {
            "mode": "base_only",
            "adapter_path": None,
            "decision": "do_not_start_new_global_lora",
        },
        "process_id": int(args.process_id),
        "bind": args.bind,
        "port": int(args.port),
        "endpoint": f"http://{args.bind}:{int(args.port)}/v1",
        **artifact,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model-config", required=True)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--model-revision")
    parser.add_argument("--gguf-path", default=None)
    parser.add_argument("--mtp-draft-path", default=None)
    parser.add_argument("--binary-path", default=None)
    parser.add_argument("--app-data-dir", default=None)
    parser.add_argument("--hub-cache", default=None, help="Deprecated legacy flag; ignored for GGUF resolution.")
    parser.add_argument("--process-id", required=True, type=int)
    parser.add_argument("--bind", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--server-command", required=True)
    args = parser.parse_args()
    receipt = build_receipt(args)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(output)
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

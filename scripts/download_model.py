#!/usr/bin/env python3
"""Download and SHA-256 verify a catalog GGUF model and pinned llama-server binary."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if SRC_DIR.exists() and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agronomy_agent.inference import (
    DEFAULT_MODEL_CATALOG,
    DEFAULT_RELEASES_MANIFEST,
    download_catalog_model,
    find_catalog_model,
    install_llama_server_binary,
)
from agronomy_agent.runtime_profiles import DEFAULT_MODEL_CONFIG


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Download and SHA-256 verify a catalog GGUF model and the pinned "
            "platform llama-server binary into the managed app-data directory."
        )
    )
    parser.add_argument(
        "--model",
        "--model-id",
        dest="model",
        default=None,
        help="Catalog model ID (e.g. gemma-4-e2b-it, gemma-4-e4b-it).",
    )
    parser.add_argument("--revision", default=None)
    parser.add_argument(
        "--model-config",
        default=None,
        help=(
            "YAML model profile. The serving model ID and model_revision are used, "
            "and conflicting --model/--revision values are rejected. When neither "
            f"--model nor --model-config is supplied, {DEFAULT_MODEL_CONFIG} is used."
        ),
    )
    parser.add_argument(
        "--app-data-dir",
        default=None,
        help="Managed app-data directory (defaults to per-user OS application data dir).",
    )
    parser.add_argument(
        "--catalog",
        default=DEFAULT_MODEL_CATALOG,
        help="Path to model_catalog.json.",
    )
    parser.add_argument(
        "--releases-manifest",
        default=DEFAULT_RELEASES_MANIFEST,
        help="Path to llama_server_releases.json.",
    )
    parser.add_argument(
        "--mmproj",
        action="store_true",
        help="Also download and verify the optional multimodal projector (mmproj) GGUF.",
    )
    parser.add_argument(
        "--mtp-draft",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Download and verify the optional Multi-Token Prediction (MTP) drafter GGUF when defined in the catalog (default: enabled; pass --no-mtp-draft to skip).",
    )
    parser.add_argument(
        "--skip-binary",
        action="store_true",
        help="Download only the GGUF model without installing the pinned llama-server binary.",
    )
    parser.add_argument(
        "--binary-only",
        action="store_true",
        help="Install only the pinned llama-server binary without downloading a GGUF model.",
    )
    parser.add_argument(
        "--platform",
        default=None,
        help="Explicit release platform key override (e.g. macos-arm64, linux-cuda-x64, win-vulkan-x64).",
    )
    return parser


def resolve_download_request(args: argparse.Namespace) -> tuple[str, str | None]:
    configured_model: str | None = None
    configured_revision: str | None = None
    model_config = args.model_config
    if not model_config and not args.model:
        model_config = DEFAULT_MODEL_CONFIG
    if model_config:
        config_path = Path(model_config).expanduser()
        if not config_path.is_absolute():
            config_path = REPO_ROOT / config_path
        config_path = config_path.resolve()
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(config, dict):
            raise ValueError("model configuration must contain a YAML mapping")
        configured_model = str(
            config.get("serving_model_id") or config.get("model_id") or ""
        ).strip()
        configured_revision = str(config.get("model_revision") or "").strip() or None
        if not configured_model:
            raise ValueError("model configuration does not define a serving model ID")
        if args.model and args.model != configured_model:
            raise ValueError(
                f"--model {args.model} conflicts with configured serving model "
                f"{configured_model}"
            )
        if (
            args.revision
            and configured_revision
            and args.revision != configured_revision
        ):
            raise ValueError(
                f"--revision {args.revision} conflicts with configured revision "
                f"{configured_revision}"
            )
    model = str(args.model or configured_model or "").strip()
    revision = str(args.revision or configured_revision or "").strip() or None
    if not model:
        raise ValueError("model ID must not be empty")
    return model, revision


def download_model(args: argparse.Namespace) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    if not getattr(args, "skip_binary", False):
        binary = install_llama_server_binary(
            app_data_dir=getattr(args, "app_data_dir", None),
            manifest_path=getattr(args, "releases_manifest", DEFAULT_RELEASES_MANIFEST),
            platform_key=getattr(args, "platform", None),
        )
        result["binary_path"] = str(binary.path)
        result["binary_sha256"] = binary.sha256
        result["release_tag"] = binary.release_tag
        result["platform_key"] = binary.platform_key

    if not getattr(args, "binary_only", False):
        model, revision = resolve_download_request(args)
        catalog_path = getattr(args, "catalog", DEFAULT_MODEL_CATALOG)
        catalog_spec = find_catalog_model(model, catalog_path=catalog_path)
        if catalog_spec is None:
            raise ValueError(f"Model {model!r} is not in {catalog_path}")
        if revision and revision != catalog_spec.revision:
            raise ValueError(
                f"Requested revision {revision} does not match pinned catalog revision "
                f"{catalog_spec.revision} for {catalog_spec.model_id}"
            )
        spec = download_catalog_model(
            catalog_spec.model_id,
            app_data_dir=getattr(args, "app_data_dir", None),
            catalog_path=catalog_path,
            include_mmproj=bool(getattr(args, "mmproj", False)),
            include_mtp_draft=bool(getattr(args, "mtp_draft", True)),
        )
        result["model_id"] = spec.model_id
        result["model_revision"] = spec.model_revision
        result["gguf_path"] = str(spec.gguf_path)
        result["gguf_sha256"] = spec.expected_sha256
        result["mmproj_path"] = str(spec.mmproj_path) if spec.mmproj_path else None
        result["mmproj_sha256"] = spec.mmproj_expected_sha256
        result["mtp_draft_path"] = str(spec.mtp_draft_path) if spec.mtp_draft_path else None
        result["mtp_draft_sha256"] = spec.mtp_draft_expected_sha256
    return result


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = download_model(args)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

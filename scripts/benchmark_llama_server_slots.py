#!/usr/bin/env python3
"""Colab L4 / local llama-server parallel-slot (-np N) headroom sweep tool.

Launches managed ``llama-server`` sequentially across requested ``-np N`` slot
counts with strict eval isolation (``--no-cache-prompt -sps 0.0 -fa on -ngl 99
-c <N * context_per_slot> --jinja --reasoning-budget 0``), runs ``N``-way
concurrent agronomy prompts, samples peak GPU VRAM (via ``nvidia-smi``) or
process RSS (macOS Metal / CPU), verifies 0 errors and ``cache_n == 0``, and
prints a comparison table for empirically selecting the optimal ``-np`` value.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import platform
import subprocess
import sys
import threading
import time
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agronomy_agent.inference import (  # noqa: E402
    LlamaServerManager,
    OpenAICompatibleGenerator,
    resolve_local_gguf,
)

AGRONOMY_PROMPTS: tuple[str, ...] = (
    "Explain why clubroot management in Western Canadian canola depends on multi-year rotation breaks, resistant cultivars, and sanitation rather than relying on a single resistant variety.",
    "Outline the field observations and soil-test evidence required before deciding whether a spring wheat stand in Manitoba needs an in-season nitrogen top-dress.",
    "Compare the agronomic trade-offs of shallow residue incorporation versus standing stubble for snow trapping, spring soil warming, and erosion control in the Brown soil zone.",
    "Explain how soil texture, organic matter, and drainage class interact to affect seeding-date trafficability and early root establishment in barley.",
    "Describe the diagnostic steps needed to distinguish physiological leaf flecking from fungal foliar disease in winter wheat before any fungicide decision is considered.",
    "Explain why regional satellite NDVI or soil-survey map units provide scouting context rather than field-level fertilizer rate authority.",
    "Summarize key scouting intervals and economic-threshold principles for managing flea beetles in emerging canola seedlings.",
    "Explain how soil salinity and high water tables reduce crop emergence and what lab measurements separate saline from sodic conditions.",
    "Discuss how pulse-cereal rotations influence nitrogen credit expectations and why field-specific residual nitrate testing remains necessary.",
    "Explain the difference between seeding rate in lb/ac and target plant stand in plants/m^2, and list the seed-lot metrics required to convert between them.",
    "Describe how compaction below the tillage layer alters moisture infiltration and root architecture in clay loam soils, and what field probes verify its depth.",
    "Outline best practices for sampling soil nutrients across variable topography so composite lab values do not mask hilltop versus depression differences.",
)


def _parse_slots(raw: str) -> list[int]:
    slots: list[int] = []
    for part in raw.split(","):
        text = part.strip()
        if not text:
            continue
        value = int(text)
        if value <= 0:
            raise ValueError(f"slot count must be positive: {value}")
        slots.append(value)
    if not slots:
        raise ValueError("--slots must contain at least one positive integer")
    return slots


def _query_nvidia_vram_mb() -> float | None:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            values = [float(line.strip()) for line in proc.stdout.strip().splitlines() if line.strip()]
            if values:
                return max(values)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def _query_process_rss_mb(pid: int | None) -> float | None:
    if pid is None or pid <= 0:
        return None
    try:
        proc = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            kb = float(proc.stdout.strip().splitlines()[0])
            return round(kb / 1024.0, 2)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


class _MemorySampler:
    """Poll peak GPU VRAM (CUDA) or server process RSS (Metal/CPU) during a sweep point."""

    def __init__(self, pid: int | None, interval_seconds: float = 0.25) -> None:
        self._pid = pid
        self._interval = interval_seconds
        self._stop = threading.Event()
        self.peak_vram_mb: float | None = None
        self.memory_source: str = "unavailable"
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._sample_once()
        self._thread.start()

    def stop(self) -> tuple[float | None, str]:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._sample_once()
        return self.peak_vram_mb, self.memory_source

    def _sample_once(self) -> None:
        vram = _query_nvidia_vram_mb()
        if vram is not None:
            self.memory_source = "nvidia_smi_vram_mb"
            if self.peak_vram_mb is None or vram > self.peak_vram_mb:
                self.peak_vram_mb = round(vram, 1)
            return
        rss = _query_process_rss_mb(self._pid)
        if rss is not None:
            self.memory_source = (
                "macos_llama_server_rss_mb"
                if platform.system() == "Darwin"
                else "process_rss_mb"
            )
            if self.peak_vram_mb is None or rss > self.peak_vram_mb:
                self.peak_vram_mb = round(rss, 1)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self._sample_once()


def _build_prompts(count: int, *, slots: int) -> list[list[dict[str, str]]]:
    prompts: list[list[dict[str, str]]] = []
    for index in range(count):
        base = AGRONOMY_PROMPTS[index % len(AGRONOMY_PROMPTS)]
        # Distinct prefix token per prompt ensures zero accidental prompt-cache prefix sharing.
        salted = f"[sweep-np{slots}-case-{index + 1:03d}] {base}"
        prompts.append(
            [
                {
                    "role": "system",
                    "content": (
                        "You are an agronomy research assistant. Provide a concise, structured, "
                        "practical explanation grounded in agronomic principles and clearly note "
                        "what field measurements or local authority remain needed."
                    ),
                },
                {"role": "user", "content": salted},
            ]
        )
    return prompts


def benchmark_slot_count(
    *,
    model_id: str,
    slots: int,
    prompt_count: int,
    max_tokens: int,
    context_per_slot: int,
    n_gpu_layers: int,
    batch_size: int,
    ubatch_size: int,
    timeout_seconds: float,
    core_608_unique_obs: int,
) -> dict[str, Any]:
    """Run one isolated ``-np <slots>`` sweep point and always stop ``llama-server``."""

    model_spec = resolve_local_gguf(model_id)
    total_context = int(slots) * int(context_per_slot)
    manager = LlamaServerManager()
    errors = 0
    error_samples: list[str] = []
    completed = 0
    total_gen_tokens = 0
    cache_n_max = 0
    cache_violations = 0
    peak_vram_mb: float | None = None
    memory_source = "unavailable"
    wall_sec = 0.0

    try:
        handle = manager.ensure_running(
            model_spec,
            context_size=total_context,
            n_gpu_layers=n_gpu_layers,
            parallel_slots=slots,
            cache_mode="eval",
            batch_size=batch_size,
            ubatch_size=ubatch_size,
        )
        sampler = _MemorySampler(handle.pid)
        prompts = _build_prompts(prompt_count, slots=slots)

        def _run_prompt(messages: list[dict[str, str]]) -> dict[str, Any]:
            gen = OpenAICompatibleGenerator(
                model_id=model_spec.model_id,
                base_url=handle.base_url,
                api_key=handle.api_key,
                timeout_seconds=timeout_seconds,
                max_tokens=max_tokens,
                temperature=0.0,
                top_p=0.9,
                top_k=0,
                seed=42,
                use_stream_generate=True,
                prompt_cache_enabled=False,
                cache_mode="eval",
                parallel_slots=slots,
            )
            try:
                _ = gen.generate(messages)
                return dict(gen.last_generation_stats)
            finally:
                gen.close()

        sampler.start()
        started = time.perf_counter()
        try:
            with ThreadPoolExecutor(max_workers=slots) as pool:
                futures = [pool.submit(_run_prompt, msgs) for msgs in prompts]
                for fut in as_completed(futures):
                    try:
                        stats = fut.result()
                        completed += 1
                        total_gen_tokens += int(stats.get("generation_tokens") or 0)
                        cached = int(stats.get("cached_prompt_tokens") or 0)
                        if cached > cache_n_max:
                            cache_n_max = cached
                        if cached != 0 or stats.get("prompt_cache_enabled") is not False:
                            cache_violations += 1
                    except Exception as exc:
                        errors += 1
                        if len(error_samples) < 3:
                            error_samples.append(f"{type(exc).__name__}: {str(exc)[:160]}")
        finally:
            wall_sec = max(1e-6, time.perf_counter() - started)
            peak_vram_mb, memory_source = sampler.stop()
    except Exception as exc:
        errors = max(errors, 1)
        error_samples.append(f"startup:{type(exc).__name__}: {str(exc)[:200]}")
    finally:
        manager.stop()

    obs_per_min = (completed / wall_sec) * 60.0 if completed > 0 and wall_sec > 0 else 0.0
    agg_decode_tps = total_gen_tokens / wall_sec if total_gen_tokens > 0 and wall_sec > 0 else 0.0
    est_core608_min = (core_608_unique_obs / obs_per_min) if obs_per_min > 0 else None
    return {
        "slots": slots,
        "context_size": total_context,
        "prompts_requested": prompt_count,
        "prompts_completed": completed,
        "errors": errors,
        "error_samples": error_samples,
        "cache_n_max": cache_n_max,
        "cache_violations": cache_violations,
        "peak_vram_mb": peak_vram_mb,
        "memory_source": memory_source,
        "wall_sec": round(wall_sec, 2),
        "total_gen_tokens": total_gen_tokens,
        "obs_per_min": round(obs_per_min, 2),
        "agg_decode_tps": round(agg_decode_tps, 2),
        "est_core608_min": round(est_core608_min, 1) if est_core608_min is not None else None,
    }


def format_comparison_table(rows: list[dict[str, Any]]) -> str:
    header = (
        f"{'slots':>5} | {'peak_vram_mb':>12} | {'wall_sec':>8} | "
        f"{'obs_per_min':>11} | {'agg_decode_tps':>14} | {'est_core608_min':>15} | "
        f"{'errors':>6} | {'cache_n_max':>11}"
    )
    divider = "-" * len(header)
    lines = [header, divider]
    for row in rows:
        vram_str = f"{row['peak_vram_mb']:.1f}" if row["peak_vram_mb"] is not None else "n/a"
        est_str = f"{row['est_core608_min']:.1f}" if row["est_core608_min"] is not None else "n/a"
        lines.append(
            f"{row['slots']:>5} | {vram_str:>12} | {row['wall_sec']:>8.2f} | "
            f"{row['obs_per_min']:>11.2f} | {row['agg_decode_tps']:>14.2f} | {est_str:>15} | "
            f"{row['errors']:>6} | {row['cache_n_max']:>11}"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-config",
        type=Path,
        default=ROOT / "configs/model.yaml",
        help="Model YAML config to read serving_model_id / model_id from.",
    )
    parser.add_argument(
        "--model-id",
        default=None,
        help="Optional catalog model_id or GGUF path override (defaults to --model-config).",
    )
    parser.add_argument(
        "--slots",
        default="8,12,16",
        help="Comma-separated -np parallel slot counts to sweep (default: 8,12,16).",
    )
    parser.add_argument(
        "--prompts",
        type=int,
        default=24,
        help="Number of concurrent agronomy prompts per slot count (default: 24).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=640,
        help="Max generation tokens per prompt (default: 640).",
    )
    parser.add_argument(
        "--context-per-slot",
        type=int,
        default=8192,
        help="Context tokens per slot; total -c = slots * context_per_slot (default: 8192).",
    )
    parser.add_argument(
        "--n-gpu-layers",
        type=int,
        default=99,
        help="GPU offload layers (-ngl, default: 99).",
    )
    parser.add_argument("--batch-size", type=int, default=2048)
    parser.add_argument("--ubatch-size", type=int, default=512)
    parser.add_argument("--timeout-seconds", type=float, default=180.0)
    parser.add_argument(
        "--core-608-unique-obs",
        type=int,
        default=2420,
        help="Unique observations in core-608 for runtime projection (default: 2420).",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to write JSON sweep results.",
    )
    args = parser.parse_args()

    slots_list = _parse_slots(args.slots)
    if args.prompts <= 0 or args.max_tokens <= 0 or args.context_per_slot <= 0:
        parser.error("--prompts, --max-tokens, and --context-per-slot must be positive integers")

    model_id = args.model_id
    if not model_id:
        cfg_path = args.model_config if args.model_config.is_absolute() else ROOT / args.model_config
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        model_id = str(cfg.get("serving_model_id") or cfg.get("model_id") or "").strip()
    if not model_id:
        parser.error("Could not resolve model_id from --model-config or --model-id")

    print(
        f"Benchmarking llama-server slots={slots_list} model={model_id} "
        f"prompts={args.prompts} max_tokens={args.max_tokens} ctx_per_slot={args.context_per_slot}",
        flush=True,
    )
    rows: list[dict[str, Any]] = []
    for slot_count in slots_list:
        print(f"-> Running -np {slot_count} (-c {slot_count * args.context_per_slot})...", flush=True)
        row = benchmark_slot_count(
            model_id=model_id,
            slots=slot_count,
            prompt_count=args.prompts,
            max_tokens=args.max_tokens,
            context_per_slot=args.context_per_slot,
            n_gpu_layers=args.n_gpu_layers,
            batch_size=args.batch_size,
            ubatch_size=args.ubatch_size,
            timeout_seconds=args.timeout_seconds,
            core_608_unique_obs=args.core_608_unique_obs,
        )
        rows.append(row)

    print()
    print(format_comparison_table(rows))
    valid = [r for r in rows if r["errors"] == 0 and r["cache_violations"] == 0 and r["obs_per_min"] > 0]
    recommended = max(valid, key=lambda r: r["obs_per_min"]) if valid else None
    if recommended is not None:
        print(
            f"\nRecommended: --parallel-slots {recommended['slots']} "
            f"({recommended['obs_per_min']:.2f} obs/min, {recommended['agg_decode_tps']:.1f} agg tok/s, "
            f"est core-608: {recommended['est_core608_min']} min, "
            f"peak memory: {recommended['peak_vram_mb']} MB [{recommended['memory_source']}])"
        )
    else:
        print("\nWARNING: No error-free, zero-cache-violation slot configuration succeeded.")

    if args.output_json is not None:
        payload = {
            "schema_version": "open_agronomy_agent.llama_server_slot_sweep.v1",
            "model_id": model_id,
            "prompts": args.prompts,
            "max_tokens": args.max_tokens,
            "context_per_slot": args.context_per_slot,
            "core_608_unique_obs": args.core_608_unique_obs,
            "results": rows,
            "recommended_slots": recommended["slots"] if recommended is not None else None,
        }
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())

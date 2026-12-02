"""Managed cross-platform llama-server subprocess lifecycle with zero-orphan cleanup."""

from __future__ import annotations

import atexit
from collections import deque
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Iterator
import weakref

import httpx

from agronomy_agent.inference.binary_installer import (
    DEFAULT_RELEASES_MANIFEST,
    VerifiedBinary,
    resolve_llama_server_binary,
    verify_gguf_file,
)
from agronomy_agent.inference.protocol import LlamaServerModelSpec
from agronomy_agent.paths import minimized_path_reference


RUNTIME_IDENTITY_SCHEMA = "open_agronomy_agent.llama_server_runtime_identity.v1"
_EXTERNAL_URL_ENV_VARS = ("AGRONOMY_LLM_BASE_URL", "AGRONOMY_AGENT_MODEL_BASE_URL")
_EXTERNAL_API_KEY_ENV_VARS = ("AGRONOMY_LLM_API_KEY", "AGRONOMY_AGENT_MODEL_API_KEY")


def resolve_external_llm_base_url(explicit: str | None = None) -> str | None:
    """Return a configured external OpenAI-compatible base URL, if any."""

    if explicit is not None and str(explicit).strip():
        return str(explicit).strip().rstrip("/")
    for name in _EXTERNAL_URL_ENV_VARS:
        value = os.getenv(name, "").strip()
        if value:
            return value.rstrip("/")
    return None


def resolve_external_llm_api_key(explicit: str | None = None) -> str | None:
    """Return a configured external API key, if any."""

    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    for name in _EXTERNAL_API_KEY_ENV_VARS:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return None


@dataclass(frozen=True)
class ServerHandle:
    """Connection handle returned by ``LlamaServerManager.ensure_running``."""

    base_url: str
    api_key: str | None
    is_managed: bool
    model_id: str | None = None
    port: int | None = None
    pid: int | None = None
    cache_mode: str = "interactive"
    parallel_slots: int = 1


@dataclass(frozen=True)
class _LaunchFingerprint:
    binary_path: str
    binary_sha256: str
    gguf_path: str
    gguf_sha256: str
    mmproj_path: str | None
    mmproj_sha256: str | None
    mtp_draft_path: str | None
    mtp_draft_sha256: str | None
    mtp_draft_n_max: int | None
    mtp_draft_active: bool
    context_size: int
    n_gpu_layers: int
    parallel_slots: int
    cache_mode: str
    cache_reuse: int
    flash_attention: bool
    reasoning_budget: int
    reasoning_format: str
    batch_size: int | None
    ubatch_size: int | None


class _WindowsJobObject:
    """Win32 Job Object that kills child processes automatically when closed."""

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform != "win32":
            return
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise OSError("CreateJobObjectW failed")

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            handle,
            self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(handle)
            raise OSError("SetInformationJobObject(KILL_ON_JOB_CLOSE) failed")
        self._handle = int(handle)

    def assign_process(self, proc: subprocess.Popen[Any]) -> None:
        if sys.platform != "win32" or self._handle is None:
            return
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        proc_handle = int(getattr(proc, "_handle", 0))
        if proc_handle:
            if not kernel32.AssignProcessToJobObject(self._handle, proc_handle):
                raise OSError("AssignProcessToJobObject failed")

    def close(self) -> None:
        if sys.platform != "win32" or self._handle is None:
            return
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = self._handle
        self._handle = None
        kernel32.CloseHandle(handle)


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return int(sock.getsockname()[1])


def _is_gemma4_model(model_spec: LlamaServerModelSpec) -> bool:
    family = (model_spec.family or "").strip().lower()
    if family in {"gemma4", "gemma-4"}:
        return True
    combined = f"{model_spec.model_id} {model_spec.gguf_path.name}".lower()
    return "gemma-4" in combined or "gemma4" in combined


def is_mtp_draft_active(
    model_spec: LlamaServerModelSpec,
    *,
    cache_mode: str = "interactive",
    parallel_slots: int = 1,
    allow_mtp_in_eval: bool = False,
) -> bool:
    """Return True only when MTP speculative drafting satisfies all launch safety guards."""

    return (
        model_spec.mtp_draft_path is not None
        and model_spec.mmproj_path is None
        and (
            (cache_mode == "interactive" and int(parallel_slots) == 1)
            or (cache_mode == "eval" and bool(allow_mtp_in_eval))
        )
    )


def build_server_command(
    *,
    binary_path: Path,
    model_spec: LlamaServerModelSpec,
    port: int,
    api_key: str,
    context_size: int,
    n_gpu_layers: int,
    parallel_slots: int = 1,
    cache_mode: str = "interactive",
    cache_reuse: int = 256,
    batch_size: int | None = None,
    ubatch_size: int | None = None,
    allow_mtp_in_eval: bool = False,
) -> list[str]:
    """Construct the ``shell=False`` argv for launching ``llama-server``."""

    if cache_mode not in {"interactive", "eval"}:
        raise ValueError(f"cache_mode must be 'interactive' or 'eval', got {cache_mode!r}")
    if context_size <= 0:
        raise ValueError("context_size must be a positive integer")
    if parallel_slots <= 0:
        raise ValueError("parallel_slots must be a positive integer")
    if n_gpu_layers < 0:
        raise ValueError("n_gpu_layers must be >= 0")

    kv_cache_type = (model_spec.kv_cache_type or "f16").strip().lower()
    if kv_cache_type != "f16":
        if _is_gemma4_model(model_spec):
            raise ValueError(
                "Gemma 4 requires kv_cache_type='f16'; KV cache quantization "
                "(-ctk/-ctv q8_0/q4_0) degrades accuracy and decode speed."
            )
        raise ValueError(f"Unsupported kv_cache_type {kv_cache_type!r}; keep 'f16'.")

    argv: list[str] = [
        str(binary_path),
        "-m",
        str(model_spec.gguf_path),
        "--alias",
        model_spec.model_id,
        "--host",
        "127.0.0.1",
        "--port",
        str(int(port)),
        "--api-key",
        api_key,
        "--jinja",
        "-fa",
        "on" if model_spec.flash_attention else "off",
        "--reasoning-budget",
        str(int(model_spec.reasoning_budget)),
        "--reasoning-format",
        str(model_spec.reasoning_format or "deepseek"),
        "-c",
        str(int(context_size)),
        "-ngl",
        str(int(n_gpu_layers)),
        "-np",
        str(int(parallel_slots)),
    ]
    if cache_mode == "eval":
        argv.extend(["--no-cache-prompt", "-sps", "0.0"])
    else:
        argv.extend(["--cache-reuse", str(max(0, int(cache_reuse)))])

    if model_spec.mmproj_path is not None:
        argv.extend(["--mmproj", str(model_spec.mmproj_path)])

    if is_mtp_draft_active(
        model_spec,
        cache_mode=cache_mode,
        parallel_slots=parallel_slots,
        allow_mtp_in_eval=allow_mtp_in_eval,
    ):
        assert model_spec.mtp_draft_path is not None
        if (
            isinstance(model_spec.mtp_draft_n_max, bool)
            or not isinstance(model_spec.mtp_draft_n_max, int)
            or model_spec.mtp_draft_n_max <= 0
        ):
            raise ValueError("mtp_draft_n_max must be a positive integer")
        verify_gguf_file(
            model_spec.mtp_draft_path,
            expected_sha256=model_spec.mtp_draft_expected_sha256,
            expected_bytes=model_spec.mtp_draft_expected_bytes,
        )
        argv.extend(
            [
                "-md",
                str(model_spec.mtp_draft_path),
                "--spec-type",
                "draft-mtp",
                "--spec-draft-n-max",
                str(int(model_spec.mtp_draft_n_max)),
            ]
        )

    if batch_size is not None:
        argv.extend(["-b", str(int(batch_size))])
    if ubatch_size is not None:
        argv.extend(["-ub", str(int(ubatch_size))])
    return argv


def _redacted_command_sha256(argv: list[str]) -> str:
    redacted: list[str] = []
    skip_next = False
    for token in argv:
        if skip_next:
            redacted.append("<redacted>")
            skip_next = False
            continue
        redacted.append(token)
        if token == "--api-key":
            skip_next = True
    return hashlib.sha256(json.dumps(redacted).encode("utf-8")).hexdigest()


def _atexit_stop(manager_ref: weakref.ReferenceType[LlamaServerManager]) -> None:
    manager = manager_ref()
    if manager is not None:
        try:
            manager.stop()
        except Exception:
            pass


class LlamaServerManager:
    """Lifecycle manager for a private loopback ``llama-server`` sidecar process."""

    def __init__(
        self,
        *,
        app_data_dir: str | Path | None = None,
        releases_manifest_path: str | Path = DEFAULT_RELEASES_MANIFEST,
        platform_key: str | None = None,
        external_base_url: str | None = None,
        external_api_key: str | None = None,
        startup_timeout_seconds: float = 120.0,
        health_poll_interval_seconds: float = 0.2,
        stop_timeout_seconds: float = 5.0,
        drain_timeout_seconds: float = 30.0,
    ) -> None:
        self._app_data_dir = Path(app_data_dir).expanduser().resolve() if app_data_dir is not None else None
        self._releases_manifest_path = releases_manifest_path
        self._platform_key = platform_key
        self._explicit_external_base_url = external_base_url
        self._explicit_external_api_key = external_api_key
        self._startup_timeout_seconds = float(startup_timeout_seconds)
        self._health_poll_interval_seconds = float(health_poll_interval_seconds)
        self._stop_timeout_seconds = float(stop_timeout_seconds)
        self._drain_timeout_seconds = float(drain_timeout_seconds)

        self._lock = threading.RLock()
        self._turn_cond = threading.Condition(self._lock)
        self._active_turns = 0
        self._swapping = False

        self._proc: subprocess.Popen[bytes] | None = None
        self._pgid: int | None = None
        self._win_job: _WindowsJobObject | None = None
        self._stderr_lines: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None

        self._handle: ServerHandle | None = None
        self._fingerprint: _LaunchFingerprint | None = None
        self._binary: VerifiedBinary | None = None
        self._model_spec: LlamaServerModelSpec | None = None
        self._verified_gguf_sha256: str | None = None
        self._verified_mmproj_sha256: str | None = None
        self._verified_mtp_draft_sha256: str | None = None
        self._server_command_sha256: str | None = None

        atexit.register(_atexit_stop, weakref.ref(self))

    @property
    def external_base_url(self) -> str | None:
        return resolve_external_llm_base_url(self._explicit_external_base_url)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def active_handle(self) -> ServerHandle | None:
        with self._lock:
            if self.external_base_url:
                return ServerHandle(
                    base_url=self.external_base_url,
                    api_key=resolve_external_llm_api_key(self._explicit_external_api_key),
                    is_managed=False,
                )
            if self._proc is not None and self._proc.poll() is None:
                return self._handle
            return None

    @contextmanager
    def acquire_turn(self) -> Iterator[None]:
        """Track an active generation turn so model swaps drain cleanly before stopping."""

        with self._turn_cond:
            while self._swapping:
                self._turn_cond.wait(timeout=0.1)
            self._active_turns += 1
        try:
            yield
        finally:
            with self._turn_cond:
                self._active_turns = max(0, self._active_turns - 1)
                if self._active_turns == 0:
                    self._turn_cond.notify_all()

    def _drain_active_turns_locked(self) -> None:
        deadline = time.monotonic() + self._drain_timeout_seconds
        while self._active_turns > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {self._drain_timeout_seconds:.1f}s waiting for "
                    f"{self._active_turns} active generation turn(s) to finish before model swap."
                )
            self._turn_cond.wait(timeout=min(0.1, remaining))

    def ensure_running(
        self,
        model_spec: LlamaServerModelSpec | None = None,
        *,
        context_size: int | None = None,
        n_gpu_layers: int | None = None,
        parallel_slots: int = 1,
        cache_mode: str = "interactive",
        cache_reuse: int = 256,
        batch_size: int | None = None,
        ubatch_size: int | None = None,
        allow_mtp_in_eval: bool = False,
    ) -> ServerHandle:
        """Ensure a healthy server is serving ``model_spec``, swapping cleanly if needed.

        If ``AGRONOMY_LLM_BASE_URL`` or ``AGRONOMY_AGENT_MODEL_BASE_URL`` (or
        ``external_base_url``) is configured, spawns zero sidecar and returns
        the external endpoint handle immediately.
        """

        external_url = self.external_base_url
        if external_url:
            return ServerHandle(
                base_url=external_url,
                api_key=resolve_external_llm_api_key(self._explicit_external_api_key),
                is_managed=False,
                model_id=model_spec.model_id if model_spec is not None else None,
                cache_mode=cache_mode,
                parallel_slots=parallel_slots,
            )

        if model_spec is None:
            raise ValueError("model_spec is required when launching managed llama-server")

        # Verify binary & GGUF before touching any running process so a missing
        # target raises LocalModelSnapshotUnavailable cleanly without disruption.
        binary = resolve_llama_server_binary(
            app_data_dir=self._app_data_dir,
            manifest_path=self._releases_manifest_path,
            platform_key=self._platform_key,
        )
        gguf_sha = verify_gguf_file(
            model_spec.gguf_path,
            expected_sha256=model_spec.expected_sha256,
            expected_bytes=model_spec.expected_bytes,
        )
        mmproj_sha: str | None = None
        if model_spec.mmproj_path is not None:
            mmproj_sha = verify_gguf_file(
                model_spec.mmproj_path,
                expected_sha256=model_spec.mmproj_expected_sha256,
                expected_bytes=model_spec.mmproj_expected_bytes,
            )

        resolved_context = int(context_size if context_size is not None else model_spec.context_size)
        resolved_ngl = int(n_gpu_layers if n_gpu_layers is not None else binary.default_n_gpu_layers)
        resolved_parallel = int(parallel_slots)
        resolved_cache_reuse = int(cache_reuse)

        mtp_active = is_mtp_draft_active(
            model_spec,
            cache_mode=cache_mode,
            parallel_slots=resolved_parallel,
            allow_mtp_in_eval=allow_mtp_in_eval,
        )
        mtp_draft_sha: str | None = None
        mtp_draft_resolved_path: str | None = None
        mtp_draft_n_max: int | None = None
        if mtp_active and model_spec.mtp_draft_path is not None:
            mtp_draft_sha = verify_gguf_file(
                model_spec.mtp_draft_path,
                expected_sha256=model_spec.mtp_draft_expected_sha256,
                expected_bytes=model_spec.mtp_draft_expected_bytes,
            )
            mtp_draft_resolved_path = str(model_spec.mtp_draft_path.resolve())
            mtp_draft_n_max = int(model_spec.mtp_draft_n_max)

        desired = _LaunchFingerprint(
            binary_path=str(binary.path),
            binary_sha256=binary.sha256,
            gguf_path=str(model_spec.gguf_path.resolve()),
            gguf_sha256=gguf_sha,
            mmproj_path=str(model_spec.mmproj_path.resolve()) if model_spec.mmproj_path else None,
            mmproj_sha256=mmproj_sha,
            mtp_draft_path=mtp_draft_resolved_path,
            mtp_draft_sha256=mtp_draft_sha,
            mtp_draft_n_max=mtp_draft_n_max,
            mtp_draft_active=mtp_active,
            context_size=resolved_context,
            n_gpu_layers=resolved_ngl,
            parallel_slots=resolved_parallel,
            cache_mode=cache_mode,
            cache_reuse=resolved_cache_reuse,
            flash_attention=model_spec.flash_attention,
            reasoning_budget=model_spec.reasoning_budget,
            reasoning_format=model_spec.reasoning_format,
            batch_size=batch_size,
            ubatch_size=ubatch_size,
        )

        with self._turn_cond:
            if (
                self._proc is not None
                and self._proc.poll() is None
                and self._fingerprint == desired
                and self._handle is not None
            ):
                return self._handle

            self._swapping = True
            try:
                self._drain_active_turns_locked()
                self._stop_locked()
                return self._start_locked(
                    binary=binary,
                    model_spec=model_spec,
                    gguf_sha=gguf_sha,
                    mmproj_sha=mmproj_sha,
                    mtp_draft_sha=mtp_draft_sha,
                    allow_mtp_in_eval=allow_mtp_in_eval,
                    fingerprint=desired,
                )
            finally:
                self._swapping = False
                self._turn_cond.notify_all()

    def _start_locked(
        self,
        *,
        binary: VerifiedBinary,
        model_spec: LlamaServerModelSpec,
        gguf_sha: str,
        mmproj_sha: str | None,
        mtp_draft_sha: str | None,
        allow_mtp_in_eval: bool,
        fingerprint: _LaunchFingerprint,
    ) -> ServerHandle:
        port = _allocate_loopback_port()
        api_key = secrets.token_urlsafe(24)
        argv = build_server_command(
            binary_path=binary.path,
            model_spec=model_spec,
            port=port,
            api_key=api_key,
            context_size=fingerprint.context_size,
            n_gpu_layers=fingerprint.n_gpu_layers,
            parallel_slots=fingerprint.parallel_slots,
            cache_mode=fingerprint.cache_mode,
            cache_reuse=fingerprint.cache_reuse,
            batch_size=fingerprint.batch_size,
            ubatch_size=fingerprint.ubatch_size,
            allow_mtp_in_eval=allow_mtp_in_eval,
        )
        cmd_sha = _redacted_command_sha256(argv)

        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
            "shell": False,
            "cwd": str(binary.path.parent),
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        else:
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        self._stderr_lines.clear()
        proc = subprocess.Popen(argv, **popen_kwargs)
        self._proc = proc
        self._pgid = proc.pid if os.name != "nt" else None

        if sys.platform == "win32":
            try:
                job = _WindowsJobObject()
                job.assign_process(proc)
                self._win_job = job
            except OSError:
                self._win_job = None

        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(proc, self._stderr_lines),
            name=f"llama-server-stderr-{proc.pid}",
            daemon=True,
        )
        self._stderr_thread.start()

        base_url = f"http://127.0.0.1:{port}"
        try:
            self._wait_for_health(proc=proc, base_url=base_url, api_key=api_key)
        except Exception:
            self._stop_locked()
            raise

        handle = ServerHandle(
            base_url=base_url,
            api_key=api_key,
            is_managed=True,
            model_id=model_spec.model_id,
            port=port,
            pid=proc.pid,
            cache_mode=fingerprint.cache_mode,
            parallel_slots=fingerprint.parallel_slots,
        )
        self._handle = handle
        self._fingerprint = fingerprint
        self._binary = binary
        self._model_spec = model_spec
        self._verified_gguf_sha256 = gguf_sha
        self._verified_mmproj_sha256 = mmproj_sha
        self._verified_mtp_draft_sha256 = mtp_draft_sha
        self._server_command_sha256 = cmd_sha
        return handle

    @staticmethod
    def _drain_stderr(proc: subprocess.Popen[bytes], buffer: deque[str]) -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            for raw_line in iter(stream.readline, b""):
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").rstrip()
                if text:
                    buffer.append(text)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _stderr_tail(self, limit: int = 30) -> str:
        lines = list(self._stderr_lines)[-limit:]
        return "\n".join(lines) if lines else "<no stderr captured>"

    def _wait_for_health(
        self,
        *,
        proc: subprocess.Popen[bytes],
        base_url: str,
        api_key: str,
    ) -> None:
        health_url = f"{base_url}/health"
        headers = {"Authorization": f"Bearer {api_key}"}
        deadline = time.monotonic() + self._startup_timeout_seconds
        last_error: str | None = None

        with httpx.Client(timeout=2.0) as client:
            while True:
                exit_code = proc.poll()
                if exit_code is not None:
                    # Give stderr reader a brief moment to flush remaining lines.
                    if self._stderr_thread is not None:
                        self._stderr_thread.join(timeout=0.5)
                    raise RuntimeError(
                        f"llama-server exited early with status {exit_code} before becoming healthy.\n"
                        f"stderr tail:\n{self._stderr_tail()}"
                    )

                try:
                    resp = client.get(health_url, headers=headers)
                    if resp.status_code == 200:
                        try:
                            body = resp.json()
                        except ValueError:
                            body = {}
                        status = str(body.get("status", "ok")).strip().lower() if isinstance(body, dict) else "ok"
                        if status == "ok":
                            return
                        last_error = f"HTTP 200 unexpected health status: {body!r}"
                    elif resp.status_code == 503:
                        last_error = "HTTP 503 loading model"
                    else:
                        last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                except httpx.HTTPError as exc:
                    last_error = str(exc)

                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out after {self._startup_timeout_seconds:.1f}s waiting for "
                        f"llama-server /health at {health_url} (last status: {last_error}).\n"
                        f"stderr tail:\n{self._stderr_tail()}"
                    )
                time.sleep(self._health_poll_interval_seconds)

    def stop(self) -> None:
        """Terminate any managed child process cleanly, guaranteeing zero orphans."""

        with self._turn_cond:
            self._swapping = True
            try:
                self._stop_locked()
            finally:
                self._swapping = False
                self._turn_cond.notify_all()

    def _stop_locked(self) -> None:
        proc = self._proc
        pgid = self._pgid
        win_job = self._win_job
        stderr_thread = self._stderr_thread

        self._proc = None
        self._pgid = None
        self._win_job = None
        self._stderr_thread = None
        self._handle = None
        self._fingerprint = None
        self._verified_mtp_draft_sha256 = None

        if proc is not None:
            if proc.poll() is None:
                if os.name != "nt" and pgid is not None:
                    try:
                        os.killpg(pgid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        proc.terminate()
                else:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=self._stop_timeout_seconds)
                except subprocess.TimeoutExpired:
                    if os.name != "nt" and pgid is not None:
                        try:
                            os.killpg(pgid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        except OSError:
                            proc.kill()
                    else:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass

        if win_job is not None:
            try:
                win_job.close()
            except OSError:
                pass

        if stderr_thread is not None and stderr_thread.is_alive():
            stderr_thread.join(timeout=0.5)

    def runtime_identity(self) -> dict[str, Any]:
        """Return a structured, path-minimized runtime identity receipt for audit/evals."""

        external_url = self.external_base_url
        if external_url:
            return {
                "schema_version": RUNTIME_IDENTITY_SCHEMA,
                "backend": "openai_compatible_http",
                "status": "external_override",
                "managed": False,
                "endpoint": external_url,
            }

        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            if not running or self._handle is None or self._binary is None or self._model_spec is None or self._fingerprint is None:
                return {
                    "schema_version": RUNTIME_IDENTITY_SCHEMA,
                    "backend": "llama_server_local",
                    "status": "stopped",
                    "managed": True,
                }
            return {
                "schema_version": RUNTIME_IDENTITY_SCHEMA,
                "backend": "llama_server_local",
                "status": "ready",
                "managed": True,
                "model_id": self._model_spec.model_id,
                "model_revision": self._model_spec.model_revision,
                "gguf_path": minimized_path_reference(self._model_spec.gguf_path),
                "gguf_filename": self._model_spec.gguf_path.name,
                "gguf_sha256": self._verified_gguf_sha256,
                "mmproj_path": (
                    minimized_path_reference(self._model_spec.mmproj_path)
                    if self._model_spec.mmproj_path is not None
                    else None
                ),
                "mmproj_sha256": self._verified_mmproj_sha256,
                "mtp_draft_path": (
                    minimized_path_reference(self._model_spec.mtp_draft_path)
                    if self._fingerprint.mtp_draft_active and self._model_spec.mtp_draft_path is not None
                    else None
                ),
                "mtp_draft_sha256": (
                    self._verified_mtp_draft_sha256 if self._fingerprint.mtp_draft_active else None
                ),
                "mtp_draft_n_max": (
                    self._fingerprint.mtp_draft_n_max if self._fingerprint.mtp_draft_active else None
                ),
                "mtp_draft_active": self._fingerprint.mtp_draft_active,
                "binary_path": minimized_path_reference(self._binary.path),
                "binary_sha256": self._binary.sha256,
                "binary_source": self._binary.source,
                "release_tag": self._binary.release_tag,
                "platform_key": self._binary.platform_key,
                "gpu_backend": self._binary.gpu_backend,
                "context_size": self._fingerprint.context_size,
                "n_gpu_layers": self._fingerprint.n_gpu_layers,
                "parallel_slots": self._fingerprint.parallel_slots,
                "cache_mode": self._fingerprint.cache_mode,
                "kv_cache_type": "f16",
                "flash_attention": self._fingerprint.flash_attention,
                "port": self._handle.port,
                "pid": self._handle.pid,
                "server_command_sha256": self._server_command_sha256,
                "parametric_adaptation": {
                    "mode": "base_only",
                    "adapter_path": None,
                },
            }

    def __enter__(self) -> LlamaServerManager:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class AttachmentScanError(RuntimeError):
    pass


class AttachmentRejected(AttachmentScanError):
    pass


@dataclass(frozen=True)
class AttachmentScanInput:
    content: bytes
    filename: str
    content_type: str


class LocalAttachmentScanner:
    backend = "local"
    engine = "local_eicar_signature_stub"

    def scan(self, scan_input: AttachmentScanInput) -> dict[str, Any]:
        if not scan_input.content:
            raise AttachmentRejected("attachment is empty")
        if b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR" in scan_input.content:
            raise AttachmentRejected("attachment failed local malware signature scan")
        return {
            "scan_status": "passed_local_signature_stub",
            "scan_engine": self.engine,
            "scan_backend": self.backend,
            "content_type_validated": scan_input.content_type,
            "original_filename": scan_input.filename,
        }

"""Log masking filter to prevent secrets and PII from leaking into application logs."""

from __future__ import annotations

import logging
import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"(gsk_|sk-|dtk_)[A-Za-z0-9_\-]+"), r"\1***"),
    (re.compile(r"(access_token=)[^&\s]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"(?<!\d)(0\d{2})\d{4}(\d{3})(?!\d)"), r"\1****\2"),
]


def mask_sensitive_text(text: str) -> str:
    """Mask API keys, bearer tokens, and Vietnamese phone numbers in log strings."""
    masked = text
    for pattern, repl in _PATTERNS:
        masked = pattern.sub(repl, masked)
    return masked


class PIISecretMaskingFilter(logging.Filter):
    """Logging filter that masks secrets and PII before records are emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            masked = mask_sensitive_text(rendered)
            if masked != rendered:
                record.msg = masked
                record.args = ()
        except Exception:
            pass
        return True


def install_log_masking() -> None:
    """Attach PIISecretMaskingFilter to the root logger once."""
    root = logging.getLogger()
    if not any(isinstance(f, PIISecretMaskingFilter) for f in root.filters):
        root.addFilter(PIISecretMaskingFilter())

"""Correlation and sanitized diagnostics shared by workflow requests and background workers."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException

from novelvideo.utils.error_redaction import redact_error_detail

logger = logging.getLogger(__name__)
_context = ContextVar("workflow_execution_context", default=None)
_EMAIL = re.compile(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w])\+?\d(?:[ ().-]*\d){7,14}(?![\w])")
_BEARER = re.compile(r"(?i)\bbearer\s+[^\s'\",;]+")
_FIELD = re.compile(r"""(?i)\b([a-z][a-z0-9_-]*)["']?\s*[:=]""")
# Match normalized field names in JSON, mapping reprs and key=value messages.
# Qualifiers can appear on either side, e.g. user_password or billingAddressLine1.
_PRIVATE_PARTS = (
    "password", "passwd", "credential", "secret", "token", "apikey", "authorization",
    "cookie", "email", "phone", "mobile", "address", "firstname", "lastname",
    "fullname", "givenname", "familyname", "middlename", "dateofbirth",
    "socialsecurity", "passportnumber",
)


def _safe(value):
    text = _BEARER.sub("Bearer [redacted]", str(value))
    # Exception reprs can contain nested objects, quoted values with delimiters,
    # or malformed payload fragments. Preserve the diagnostic prefix and omit
    # the untrusted tail instead of guessing where a private value ends.
    for field in _FIELD.finditer(text):
        key = field.group(1).lower().replace("_", "").replace("-", "")
        if key in {"pwd", "mail", "ssn"} or any(part in key for part in _PRIVATE_PARTS):
            text = text[:field.end()] + "[redacted]"
            break
    return redact_error_detail(_PHONE.sub("[phone]", _EMAIL.sub("[email]", text)))


def current_request_id():
    return (_context.get() or {}).get("request_id")


@contextmanager
def workflow_execution(*, request_id=None, canvas_id=None, run_id=None, task_id=None):
    try:
        origin = str(UUID(str(request_id)))
    except (ValueError, TypeError):
        origin = str(uuid4())
    fields = {"request_id": origin, "execution_id": str(uuid4())}
    for key, value in (
        ("canvas_id", canvas_id),
        ("run_id", run_id),
        ("task_id", task_id),
    ):
        if value:
            fields[key] = (
                _safe(value)
                if re.fullmatch(r"[\w.:-]{1,150}", str(value))
                else "[invalid]"
            )
    token = _context.set(fields)
    try:
        yield fields
    finally:
        _context.reset(token)


def workflow_log_context():
    return " ".join(f"{key}={value}" for key, value in (_context.get() or {}).items())


def worker_peak_rss_bytes():
    # Linux reports KiB, Darwin bytes. Windows omits getrusage.
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def log_workflow_error(stage, exc, *, error_kind=None, include_message=True):
    causes = []
    seen = set()
    current = exc
    while current is not None and id(current) not in seen and len(causes) < 8:
        seen.add(id(current))
        if isinstance(current, RequestValidationError):
            # Validation errors may contain entire request bodies.
            detail = ", ".join(str(e.get("type", "invalid")) for e in current.errors())
            error_kind = error_kind or "validation"
        else:
            # Some operations classify the entire backend message as private.
            detail = _safe(current) if include_message else "[private]"
            if isinstance(current, httpx.TimeoutException):
                error_kind = error_kind or "downstream_timeout"
            elif isinstance(current, HTTPException) and current.status_code in (
                400,
                422,
            ):
                error_kind = error_kind or "validation"
        trace = current.__traceback__
        while trace is not None and trace.tb_next:
            trace = trace.tb_next
        location = None
        if trace is not None:
            code = trace.tb_frame.f_code
            location = f"{Path(code.co_filename).name}:{trace.tb_lineno}:{code.co_name}"
        causes.append(
            dict(type=type(current).__name__, reason=detail, location=location)
        )
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    if error_kind is None:
        whence = exc.__cause__ or exc
        error_kind = (
            "unknown"
            if isinstance(whence, (HTTPException, TimeoutError, httpx.RequestError))
            else "internal"
        )
    logger.warning(
        "workflow_error stage=%s error_kind=%s pid=%d %s causes=%s",
        stage,
        error_kind,
        os.getpid(),
        workflow_log_context(),
        json.dumps(causes, ensure_ascii=False),
    )

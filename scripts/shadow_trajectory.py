from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable


SENSITIVE_KEY = re.compile(r"(?i)(api.?key|token|password|passwd|secret|authorization|cookie|credential|private.?key)")
SECRET_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+"),
    re.compile(r"(?i)(api.?key|token|password|secret|authorization)\s*[:=]\s*['\"]?[^\s,;&'\"]+"),
    re.compile(r"(?i)(\"(?:api.?key|token|password|secret|authorization)\"\s*:\s*)\"[^\"]*\""),
    re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    re.compile(r"https?://[^/\s:@]+:[^@\s/]+@"),
)

ToolSummarizer = Callable[[Any], str]
_TOOL_SUMMARIZERS: dict[str, ToolSummarizer] = {}


def register_tool_summarizer(tool_name: str, summarizer: ToolSummarizer) -> None:
    _TOOL_SUMMARIZERS[tool_name.lower()] = summarizer


def record_user_prompt(base: Path, payload: dict[str, Any]) -> None:
    _record_event(
        base,
        payload,
        {
            "kind": "user",
            "text": scrub_text(str(payload.get("prompt") or "")),
        },
    )


def record_tool_use(base: Path, payload: dict[str, Any]) -> None:
    tool_name = str(payload.get("tool_name") or "unknown")
    _record_event(
        base,
        payload,
        {
            "kind": "tool",
            "tool_name": tool_name,
            "input": summarize_tool_input(tool_name, payload.get("tool_input")),
            "result": summarize_tool_response(payload.get("tool_response")),
        },
    )


def load_trajectory(base: Path, payload: dict[str, Any], max_chars: int) -> str:
    """Load the sanitized history for the whole session, not only the current turn."""
    session_directory = _session_directory(base, payload)
    events: list[tuple[str, dict[str, Any]]] = []
    if session_directory.exists():
        for path in session_directory.rglob("*.json"):
            try:
                event = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(event, dict):
                events.append((str(event.get("recorded_at_ns") or path.name), event))
    events.sort(key=lambda item: item[0])

    lines: list[str] = []
    for _, event in events:
        if event.get("kind") == "user":
            lines.append(f"User: {event.get('text', '')}")
        elif event.get("kind") == "tool":
            lines.append(
                f"Tool: {event.get('tool_name', 'unknown')}({event.get('input', '')})"
                f" · {event.get('result', '')}"
            )
    assistant = payload.get("last_assistant_message")
    if assistant:
        lines.append(f"Main: {scrub_text(str(assistant))}")
    trajectory = "\n".join(line for line in lines if line.strip())
    return _limit_trajectory(trajectory, max_chars)


def cleanup_turn(base: Path, payload: dict[str, Any]) -> None:
    """Compatibility helper; session history is intentionally retained across Stop hooks."""
    if payload.get("cleanup_turn"):
        directory = _turn_directory(base, payload)
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)


def cleanup_stale(base: Path, max_age_seconds: int = 86400) -> None:
    sessions = base / "state" / "sessions"
    if not sessions.exists():
        return
    cutoff = time.time() - max_age_seconds
    for path in sessions.iterdir():
        try:
            if path.is_dir() and path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


def summarize_tool_input(tool_name: str, value: Any) -> str:
    if value is None:
        return "no input"
    custom = _TOOL_SUMMARIZERS.get(tool_name.lower())
    if custom is not None:
        return scrub_text(custom(value))[:600]
    if tool_name.lower() in {"apply_patch", "edit"}:
        size = len(json.dumps(value, ensure_ascii=False, default=str))
        return f"patch payload, {size} characters"
    sanitized = _sanitize_value(value)
    return _compact_json(sanitized, 600)


def summarize_tool_response(value: Any) -> str:
    if value is None:
        return "completed, no model-facing result"
    if isinstance(value, str):
        return f"completed, {len(value)} characters"
    if isinstance(value, list):
        return f"completed, {len(value)} items"
    if isinstance(value, dict):
        status = _result_status(value)
        details: list[str] = []
        for key in ("exit_code", "status", "success", "isError", "is_error"):
            if key in value:
                details.append(f"{key}={value[key]}")
        details.append(f"{len(value)} fields")
        return f"{status}, " + ", ".join(details)
    return f"completed, result type {type(value).__name__}"


def scrub_text(text: str) -> str:
    scrubbed = text
    for pattern in SECRET_PATTERNS:
        scrubbed = pattern.sub(lambda match: "[REDACTED]" if match.lastindex is None else _redact_match(match), scrubbed)
    return scrubbed


def _redact_match(match: re.Match[str]) -> str:
    prefix = match.group(1) if match.lastindex else ""
    return f"{prefix}[REDACTED]"


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]" if SENSITIVE_KEY.search(str(key)) else _sanitize_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in list(value)[:20]]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def _compact_json(value: Any, limit: int) -> str:
    rendered = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return rendered if len(rendered) <= limit else rendered[: limit - 3] + "..."


def _result_status(value: dict[str, Any]) -> str:
    failed = value.get("isError") is True or value.get("is_error") is True or value.get("success") is False
    return "failed" if failed else "completed"


def _record_event(base: Path, payload: dict[str, Any], event: dict[str, Any]) -> None:
    directory = _turn_directory(base, payload)
    directory.mkdir(parents=True, exist_ok=True)
    recorded_at_ns = time.time_ns()
    stamp = f"{recorded_at_ns:020d}-{uuid.uuid4().hex}.json"
    event["recorded_at_ns"] = recorded_at_ns
    (directory / stamp).write_text(json.dumps(event, ensure_ascii=False), encoding="utf-8")


def _session_directory(base: Path, payload: dict[str, Any]) -> Path:
    return base / "state" / "sessions" / _safe_id(payload.get("session_id"), "session")


def _turn_directory(base: Path, payload: dict[str, Any]) -> Path:
    return _session_directory(base, payload) / _safe_id(payload.get("turn_id"), "turn")


def _safe_id(value: Any, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(value or fallback))
    return cleaned[:160] or fallback


def _limit_trajectory(trajectory: str, max_chars: int) -> str:
    if len(trajectory) <= max_chars:
        return trajectory
    marker = "\n... trajectory truncated ...\n"
    head = max_chars // 3
    tail = max_chars - head - len(marker)
    return trajectory[:head] + marker + trajectory[-max(0, tail):]

from __future__ import annotations

import fnmatch
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - exercised only on minimal Python installs
    yaml = None


DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "heartbeat_probability": 1 / 3,
    "max_parallel_shadows": 2,
    "default_shadow_timeout_seconds": 300,
    "max_trajectory_chars": 12000,
    "result_batch_window_ms": 400,
    "default_shadow_model": None,
    "default_thinking_level": "low",
    "random_seed": None,
    "codex_command": "codex",
}

DEFAULT_SHADOW = """---
id: completion-review
name: Completion review
enabled: true
activation_probability: 1.0
active_for_models: ["*"]
tools: [read, grep, find, ls]
---

Independently verify whether the main task is actually complete.

Check the repository state, the stated result, tests, and the visible task trajectory. Report only
concrete issues that the main task should address before finishing. Do not repeat work that is
already complete. If there is no actionable issue, return exactly NOT_RELEVANT.
"""


@dataclass(frozen=True)
class ShadowDefinition:
    id: str
    name: str
    prompt: str
    enabled: bool
    activation_probability: float
    active_for_models: tuple[str, ...]
    run_with_model: str | None
    thinking_level: str | None
    timeout_seconds: int | None
    tools: tuple[str, ...]
    debug: bool
    source_path: Path

    def matches_model(self, model: str) -> bool:
        return any(pattern == "*" or fnmatch.fnmatch(model, pattern) for pattern in self.active_for_models)


def plugin_root() -> Path:
    configured = os.environ.get("PLUGIN_ROOT")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1]


def data_root() -> Path:
    configured = os.environ.get("PLUGIN_DATA")
    if configured:
        return Path(configured).resolve()
    return plugin_root() / ".runtime-data"


def ensure_initialized(root: Path | None = None) -> Path:
    base = (root or data_root()).resolve()
    shadows = base / "shadow-minds"
    shadows.mkdir(parents=True, exist_ok=True)
    config_path = base / "config.json"
    if not config_path.exists():
        _write_json(config_path, DEFAULT_CONFIG)
    default_path = shadows / "completion-review.md"
    if not default_path.exists():
        default_path.write_text(DEFAULT_SHADOW, encoding="utf-8")
    return base


def load_config(root: Path | None = None) -> tuple[dict[str, Any], str | None]:
    base = ensure_initialized(root)
    config_path = base / "config.json"
    last_good_path = base / "config.last-good.json"
    try:
        config = _validated_config(json.loads(config_path.read_text(encoding="utf-8")))
        _write_json(last_good_path, config)
        return config, None
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        try:
            previous = _validated_config(json.loads(last_good_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, json.JSONDecodeError):
            previous = dict(DEFAULT_CONFIG)
        return previous, str(exc)


def load_shadows(root: Path | None = None) -> tuple[list[ShadowDefinition], list[str]]:
    base = ensure_initialized(root)
    definitions: list[ShadowDefinition] = []
    errors: list[str] = []
    seen: set[str] = set()
    for path in sorted((base / "shadow-minds").glob("*.md")):
        try:
            definition = parse_shadow(path)
            if definition.id in seen:
                raise ValueError(f"duplicate id: {definition.id}")
            seen.add(definition.id)
            definitions.append(definition)
        except (OSError, ValueError) as exc:
            errors.append(f"{path.name}: {exc}")
    return definitions, errors


def parse_shadow(path: Path) -> ShadowDefinition:
    metadata, prompt = _split_frontmatter(path.read_text(encoding="utf-8"))
    shadow_id = _string_value(metadata.get("id"), path.stem, "id")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", shadow_id):
        raise ValueError("id must use lower-case letters, numbers, and hyphens")
    if not prompt.strip():
        raise ValueError("prompt body is empty")

    active = _string_array(metadata.get("active_for_models"), ["*"], "active_for_models")
    tools = _string_array(metadata.get("tools"), [], "tools")
    probability = _number_in_range(metadata.get("activation_probability"), 0, 1, 0.3, "activation_probability")
    timeout_value = metadata.get("timeout_seconds")
    timeout = None if timeout_value is None else _positive_int(timeout_value, "timeout_seconds")
    return ShadowDefinition(
        id=shadow_id,
        name=_string_value(metadata.get("name"), shadow_id, "name"),
        prompt=prompt.strip(),
        enabled=_bool_value(metadata.get("enabled"), True, "enabled"),
        activation_probability=probability,
        active_for_models=tuple(active),
        run_with_model=_optional_string(metadata.get("run_with_model"), "run_with_model"),
        thinking_level=_optional_thinking(metadata.get("thinking_level")),
        timeout_seconds=timeout,
        tools=tuple(tools),
        debug=_bool_value(metadata.get("debug"), False, "debug"),
        source_path=path,
    )


def status(root: Path | None = None) -> dict[str, Any]:
    base = ensure_initialized(root)
    config, config_error = load_config(base)
    shadows, shadow_errors = load_shadows(base)
    return {
        "data_root": str(base),
        "config_path": str(base / "config.json"),
        "shadow_directory": str(base / "shadow-minds"),
        "config": config,
        "config_error": config_error,
        "shadows": [
            {
                "id": item.id,
                "name": item.name,
                "enabled": item.enabled,
                "activation_probability": item.activation_probability,
                "active_for_models": list(item.active_for_models),
                "run_with_model": item.run_with_model,
                "thinking_level": item.thinking_level,
                "timeout_seconds": item.timeout_seconds,
                "tools": list(item.tools),
                "debug": item.debug,
                "path": str(item.source_path),
            }
            for item in shadows
        ],
        "shadow_errors": shadow_errors,
    }


def _validated_config(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("config must be a JSON object")
    unknown = sorted(set(raw) - set(DEFAULT_CONFIG))
    if unknown:
        raise ValueError(f"unknown config fields: {', '.join(unknown)}")
    config = {**DEFAULT_CONFIG, **raw}
    if not isinstance(config["enabled"], bool):
        raise ValueError("enabled must be boolean")
    config["heartbeat_probability"] = _number_in_range(
        config["heartbeat_probability"], 0, 1, DEFAULT_CONFIG["heartbeat_probability"], "heartbeat_probability"
    )
    config["max_parallel_shadows"] = _bounded_int(config["max_parallel_shadows"], 1, 8, "max_parallel_shadows")
    config["default_shadow_timeout_seconds"] = _bounded_int(
        config["default_shadow_timeout_seconds"], 10, 900, "default_shadow_timeout_seconds"
    )
    config["max_trajectory_chars"] = _bounded_int(config["max_trajectory_chars"], 2000, 100000, "max_trajectory_chars")
    config["result_batch_window_ms"] = _bounded_int(config["result_batch_window_ms"], 0, 5000, "result_batch_window_ms")
    config["default_shadow_model"] = _optional_string(config["default_shadow_model"], "default_shadow_model")
    config["default_thinking_level"] = _optional_thinking(config["default_thinking_level"]) or "low"
    seed = config["random_seed"]
    if seed is not None:
        config["random_seed"] = _bounded_int(seed, 0, 0xFFFFFFFF, "random_seed")
    if not isinstance(config["codex_command"], str) or not config["codex_command"].strip():
        raise ValueError("codex_command must be a non-empty string")
    return config


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = re.match(r"^---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|$)([\s\S]*)$", text)
    if not match:
        raise ValueError("missing YAML frontmatter")
    raw = match.group(1)
    if yaml is not None:
        parsed = yaml.safe_load(raw) or {}
        if not isinstance(parsed, dict):
            raise ValueError("frontmatter must be an object")
        return dict(parsed), match.group(2)
    return _fallback_frontmatter(raw), match.group(2)


def _fallback_frontmatter(raw: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition(":")
        if not separator or not key.strip():
            raise ValueError(f"invalid frontmatter line: {line}")
        metadata[key.strip()] = _parse_scalar(value.strip())
    return metadata


def _parse_scalar(value: str) -> Any:
    if not value:
        return ""
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in {"null", "none"}:
        return None
    if value.startswith("["):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            if not value.endswith("]"):
                raise ValueError(f"invalid array value: {value}")
            parsed = [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]
        if not isinstance(parsed, list):
            raise ValueError(f"expected array value: {value}")
        return parsed
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        return float(value) if "." in value else int(value)
    except ValueError:
        pass
    return value


def _string_value(value: Any, fallback: str, name: str) -> str:
    if value is None:
        return fallback
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _optional_string(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _string_value(value, "", name)


def _string_array(value: Any, fallback: list[str], name: str) -> list[str]:
    if value is None:
        return list(fallback)
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f"{name} must be an array of non-empty strings")
    return list(dict.fromkeys(item.strip() for item in value))


def _bool_value(value: Any, fallback: bool, name: str) -> bool:
    if value is None:
        return fallback
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be boolean")
    return value


def _optional_thinking(value: Any) -> str | None:
    if value is None:
        return None
    allowed = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
    if not isinstance(value, str) or value not in allowed:
        raise ValueError("thinking_level is invalid")
    return value


def _number_in_range(value: Any, minimum: float, maximum: float, fallback: float, name: str) -> float:
    if value is None:
        return fallback
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be numeric")
    number = float(value)
    if not minimum <= number <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return number


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a positive integer")
    number = int(value)
    if number != value or number <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _bounded_int(value: Any, minimum: int, maximum: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or int(value) != value:
        raise ValueError(f"{name} must be an integer")
    number = int(value)
    if not minimum <= number <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return number


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)

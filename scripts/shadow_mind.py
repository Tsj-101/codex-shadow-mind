from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from shadow_config import (
    _validated_config,
    _write_json,
    data_root,
    ensure_initialized,
    load_config,
    load_shadows,
    parse_shadow,
    status,
)
from shadow_runtime import format_errors, format_reports, run_selected, select_shadows, selection_rng
from shadow_trajectory import cleanup_stale, load_trajectory, record_tool_use, record_user_prompt


def main() -> int:
    parser = argparse.ArgumentParser(description="Codex Shadow Mind runtime")
    subparsers = parser.add_subparsers(dest="command", required=True)

    hook = subparsers.add_parser("hook")
    hook.add_argument("event", choices=("user-prompt", "post-tool", "stop"))
    subparsers.add_parser("init")
    subparsers.add_parser("status")
    subparsers.add_parser("list")

    create = subparsers.add_parser("create")
    create.add_argument("id")
    create.add_argument("--name")
    create.add_argument("--prompt", required=True)
    create.add_argument("--activation-probability", type=float, default=0.3)
    create.add_argument("--active-for-models", nargs="+", default=["*"])
    create.add_argument("--run-with-model")
    create.add_argument("--thinking-level")
    create.add_argument("--timeout-seconds", type=int)
    create.add_argument("--tools", nargs="*", default=[])
    create.add_argument("--disabled", action="store_true")
    create.add_argument("--confirm", action="store_true")

    for command in ("enable", "disable"):
        update = subparsers.add_parser(command)
        update.add_argument("id")
        update.add_argument("--confirm", action="store_true")

    config = subparsers.add_parser("config-set")
    config.add_argument("patch", help="JSON object containing the fields to update")
    config.add_argument("--confirm", action="store_true")

    args = parser.parse_args()
    if args.command == "hook":
        return handle_hook(args.event)

    root = ensure_initialized()
    if args.command in {"init", "status", "list"}:
        print(json.dumps(status(root), indent=2, ensure_ascii=False))
        return 0
    if not args.confirm:
        print(json.dumps({"error": "write requires --confirm"}, ensure_ascii=False))
        return 2
    if args.command == "create":
        return _create_shadow(root, args)
    if args.command in {"enable", "disable"}:
        return _set_shadow_enabled(root, args.id, args.command == "enable")
    if args.command == "config-set":
        return _set_config(root, args.patch)
    return 2


def handle_hook(event: str) -> int:
    stop_event = event == "stop"
    payload = _read_payload()
    try:
        if os.environ.get("CODEX_SHADOW_MIND_CHILD") == "1":
            return _emit({}, stop_event)
        base = ensure_initialized(data_root())
        cleanup_stale(base)
        if event == "user-prompt":
            record_user_prompt(base, payload)
            return 0
        if event == "post-tool":
            record_tool_use(base, payload)
            return 0
        return _handle_stop(base, payload)
    except Exception as exc:  # Hooks must never make the main task unusable.
        if stop_event:
            return _emit({"systemMessage": f"Codex Shadow Mind failed: {exc}"}, True)
        return 0


def _handle_stop(base: Path, payload: dict[str, Any]) -> int:
    if payload.get("stop_hook_active"):
        return _emit({}, True)
    config, config_error = load_config(base)
    if not config["enabled"]:
        return _emit({}, True)
    shadows, shadow_errors = load_shadows(base)
    rng = selection_rng(config, payload.get("session_id"), payload.get("turn_id"))
    selected = select_shadows(shadows, str(payload.get("model") or ""), config, rng)
    trajectory = load_trajectory(base, payload, config["max_trajectory_chars"])
    results = run_selected(selected, trajectory, Path(payload.get("cwd") or os.getcwd()), config)
    report = format_reports(results)
    errors = [message for message in (config_error, *shadow_errors, format_errors(results)) if message]
    if report:
        response: dict[str, Any] = {"decision": "block", "reason": report}
        if errors:
            response["systemMessage"] = "Codex Shadow Mind warnings: " + "; ".join(errors)[:2000]
        return _emit(response, True)
    if errors:
        return _emit({"systemMessage": "Codex Shadow Mind warnings: " + "; ".join(errors)[:2000]}, True)
    return _emit({}, True)


def _create_shadow(root: Path, args: argparse.Namespace) -> int:
    path = root / "shadow-minds" / f"{args.id}.md"
    if path.exists():
        print(json.dumps({"error": f"shadow already exists: {args.id}"}, ensure_ascii=False))
        return 2
    source = _serialize_shadow(args)
    temporary = path.with_suffix(".md.tmp")
    try:
        temporary.write_text(source, encoding="utf-8")
        parsed = parse_shadow(temporary)
        if parsed.id != args.id:
            raise ValueError("shadow id must match the file name")
        temporary.replace(path)
    except (OSError, ValueError) as exc:
        temporary.unlink(missing_ok=True)
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"created": args.id, "path": str(path)}, ensure_ascii=False))
    return 0


def _set_shadow_enabled(root: Path, shadow_id: str, enabled: bool) -> int:
    path = root / "shadow-minds" / f"{shadow_id}.md"
    if not path.exists():
        print(json.dumps({"error": f"shadow not found: {shadow_id}"}, ensure_ascii=False))
        return 2
    try:
        source = path.read_text(encoding="utf-8")
        updated = _replace_frontmatter_field(source, "enabled", "true" if enabled else "false")
        temporary = path.with_suffix(".md.tmp")
        temporary.write_text(updated, encoding="utf-8")
        parse_shadow(temporary)
        temporary.replace(path)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"id": shadow_id, "enabled": enabled, "path": str(path)}, ensure_ascii=False))
    return 0


def _set_config(root: Path, patch_source: str) -> int:
    try:
        patch = json.loads(patch_source)
        if not isinstance(patch, dict):
            raise ValueError("config patch must be a JSON object")
        current, _ = load_config(root)
        updated = _validated_config({**current, **patch})
        _write_json(root / "config.json", updated)
        load_config(root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"config": updated}, ensure_ascii=False))
    return 0


def _serialize_shadow(args: argparse.Namespace) -> str:
    fields = [
        f"id: {args.id}",
        f"name: {json.dumps(args.name or args.id, ensure_ascii=False)}",
        f"enabled: {'false' if args.disabled else 'true'}",
        f"activation_probability: {args.activation_probability}",
        f"active_for_models: {json.dumps(args.active_for_models, ensure_ascii=False)}",
    ]
    if args.run_with_model:
        fields.append(f"run_with_model: {json.dumps(args.run_with_model, ensure_ascii=False)}")
    if args.thinking_level:
        fields.append(f"thinking_level: {args.thinking_level}")
    if args.timeout_seconds is not None:
        fields.append(f"timeout_seconds: {args.timeout_seconds}")
    if args.tools:
        fields.append(f"tools: {json.dumps(args.tools, ensure_ascii=False)}")
    return "---\n" + "\n".join(fields) + "\n---\n\n" + args.prompt.strip() + "\n"


def _replace_frontmatter_field(source: str, key: str, value: str) -> str:
    lines = source.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing YAML frontmatter")
    try:
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration as exc:
        raise ValueError("frontmatter is not closed") from exc
    for index in range(1, end):
        if lines[index].split(":", 1)[0].strip() == key:
            lines[index] = f"{key}: {value}"
            break
    else:
        lines.insert(end, f"{key}: {value}")
    return "\n".join(lines) + ("\n" if source.endswith(("\n", "\r")) else "")


def _read_payload() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("hook payload must be a JSON object")
    return parsed


def _emit(value: dict[str, Any], required: bool) -> int:
    if required or value:
        print(json.dumps(value, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

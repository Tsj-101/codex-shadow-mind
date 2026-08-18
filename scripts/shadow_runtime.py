from __future__ import annotations

import concurrent.futures
import hashlib
import os
import random
import shlex
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from shadow_config import ShadowDefinition
from shadow_trajectory import scrub_text


MAX_REPORT_CHARS = 6000


@dataclass(frozen=True)
class ShadowResult:
    shadow: ShadowDefinition
    report: str | None
    error: str | None
    duration_seconds: float = 0.0


def select_shadows(
    shadows: Iterable[ShadowDefinition],
    model: str,
    config: dict[str, Any],
    rng: random.Random | random.SystemRandom | None = None,
) -> list[ShadowDefinition]:
    generator = rng or _random_generator(config)
    if generator.random() >= config["heartbeat_probability"]:
        return []
    eligible = [
        shadow
        for shadow in shadows
        if shadow.enabled
        and shadow.matches_model(model)
        and generator.random() < shadow.activation_probability
    ]
    generator.shuffle(eligible)
    return eligible[: config["max_parallel_shadows"]]


def selection_rng(config: dict[str, Any], session_id: Any, turn_id: Any) -> random.Random | random.SystemRandom:
    seed = config.get("random_seed")
    if seed is None:
        return random.SystemRandom()
    material = f"{seed}\0{session_id or ''}\0{turn_id or ''}".encode("utf-8", errors="replace")
    derived = int.from_bytes(hashlib.sha256(material).digest()[:8], "big")
    return random.Random(derived)


def run_selected(
    shadows: list[ShadowDefinition],
    trajectory: str,
    cwd: Path,
    config: dict[str, Any],
) -> list[ShadowResult]:
    if not shadows:
        return []
    workers = min(len(shadows), config["max_parallel_shadows"])
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="shadow-mind") as pool:
        futures = [pool.submit(run_shadow, shadow, trajectory, cwd, config) for shadow in shadows]
        return [future.result() for future in futures]


def run_shadow(
    shadow: ShadowDefinition,
    trajectory: str,
    cwd: Path,
    config: dict[str, Any],
) -> ShadowResult:
    started = time.monotonic()
    prompt = build_prompt(shadow, trajectory, config)
    timeout = shadow.timeout_seconds or config["default_shadow_timeout_seconds"]
    temporary_root = Path(os.environ.get("PLUGIN_DATA") or cwd) / "state" / "tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    output_path = temporary_root / f"shadow-{uuid.uuid4().hex}.txt"
    command = _command_parts(config["codex_command"])
    command += [
        "exec",
        "--ephemeral",
        "--disable",
        "hooks",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--color",
        "never",
        "-C",
        str(cwd),
        "-o",
        str(output_path),
    ]
    model = shadow.run_with_model or config.get("default_shadow_model")
    if model:
        command += ["--model", model]
    effort = _codex_effort(shadow.thinking_level or config.get("default_thinking_level"))
    if effort:
        command += ["--config", f'model_reasoning_effort="{effort}"']
    command.append("-")
    environment = os.environ.copy()
    environment["CODEX_SHADOW_MIND_CHILD"] = "1"
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            command,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=cwd,
            env=environment,
            **kwargs,
        )
        duration = time.monotonic() - started
        if completed.returncode != 0:
            detail = scrub_text((completed.stderr or completed.stdout or "Codex exited with an error")[-1000:])
            return ShadowResult(shadow, None, detail.strip(), duration)
        report = scrub_text(output_path.read_text(encoding="utf-8").strip()) if output_path.exists() else ""
        report = _normalize_report(report)
        if not report:
            return ShadowResult(shadow, None, None, duration)
        return ShadowResult(shadow, report[:MAX_REPORT_CHARS], None, duration)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ShadowResult(shadow, None, scrub_text(str(exc)), time.monotonic() - started)
    finally:
        try:
            output_path.unlink(missing_ok=True)
        except OSError:
            pass


def build_prompt(shadow: ShadowDefinition, trajectory: str, config: dict[str, Any] | None = None) -> str:
    config = config or {}
    tools = ", ".join(shadow.tools) if shadow.tools else "the default read-only tools"
    thinking = shadow.thinking_level or config.get("default_thinking_level") or "the model default"
    return f"""You are a one-shot Shadow Mind running beside a main Codex task.

Follow the persistent responsibility below independently. You have read-only access to the current
workspace. The trajectory is sanitized: tool results are summarized and secrets are redacted.
Your configured tool scope is {tools}. Use the available read-only tools only.

First decide whether the visible task is relevant to your responsibility. If it is not relevant,
or if there is no concrete actionable finding, return exactly NOT_RELEVANT. Otherwise return only
a concise report for the main Codex task. Do not address the user directly and do not narrate your
process. Prefer evidence from the repository over assumptions. The requested thinking level is
{thinking}.

<main-agent-trajectory>
{trajectory or '(No trajectory events were captured.)'}
</main-agent-trajectory>

Shadow definition ({shadow.name} / {shadow.id}):
{shadow.prompt}
"""


def format_reports(results: list[ShadowResult]) -> str | None:
    reports = [
        f"[{item.shadow.name} / {item.shadow.id}]\n{item.report}"
        for item in results
        if item.report
    ]
    return "\n\n".join(reports) if reports else None


def format_errors(results: list[ShadowResult]) -> str | None:
    errors = [
        f"{item.shadow.name}: {item.error}"
        for item in results
        if item.error
    ]
    return "; ".join(errors)[:2000] if errors else None


def _normalize_report(report: str) -> str | None:
    cleaned = report.strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        cleaned = cleaned[3:-3].strip()
        if "\n" in cleaned:
            first, rest = cleaned.split("\n", 1)
            if first.strip().lower() in {"text", "markdown", "report"}:
                cleaned = rest.strip()
    if not cleaned or cleaned.upper() == "NOT_RELEVANT":
        return None
    return cleaned


def _random_generator(config: dict[str, Any]) -> random.Random | random.SystemRandom:
    seed = config.get("random_seed")
    return random.SystemRandom() if seed is None else random.Random(seed)


def _codex_effort(level: Any) -> str | None:
    if level is None:
        return None
    return {"off": "none", "max": "xhigh"}.get(str(level), str(level))


def _command_parts(command: str) -> list[str]:
    return shlex.split(command, posix=os.name != "nt")

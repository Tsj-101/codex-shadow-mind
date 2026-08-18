---
name: shadow-mind
description: Configure, inspect, enable, disable, or create persistent Codex Shadow Mind reviewers bundled with the codex-shadow-mind plugin.
---

# Shadow Mind management

Use this skill when the user asks to configure or inspect Codex Shadow Mind.

## Inspect first

Run the bundled runtime with `status` before proposing changes:

```powershell
python "<this-skill-directory>/../../scripts/shadow_mind.py" status
```

The result gives the actual config path and Shadow definition directory under `PLUGIN_DATA`.

## Writes require confirmation

Before creating, editing, enabling, disabling, or deleting a Shadow definition, or changing global
configuration, show the exact intended change and obtain user confirmation. Reading status does not
require confirmation. Never delete historical state or user definitions unless explicitly asked.

## Shadow definition format

Store one Markdown file per Shadow in the reported Shadow directory:

```markdown
---
id: architecture-review
name: Architecture review
enabled: true
activation_probability: 0.5
active_for_models: ["*"]
run_with_model: gpt-5.6-luna
thinking_level: low
timeout_seconds: 180
tools: [read, grep, find, ls]
debug: false
---

Review the current task for concrete architectural drift. Return exactly NOT_RELEVANT when there is
no actionable finding.
```

`run_with_model` and `timeout_seconds` are optional. IDs use lower-case letters, numbers, and
hyphens. `active_for_models` accepts shell-style patterns. Keep each responsibility focused.

## Global config

The reported `config.json` supports only:

- `enabled`
- `heartbeat_probability`
- `max_parallel_shadows`
- `default_shadow_timeout_seconds`
- `max_trajectory_chars`
- `result_batch_window_ms`
- `default_shadow_model`
- `default_thinking_level`
- `random_seed`
- `codex_command`

`tools`（工具列表）目前用于提示词和职责声明；Codex 命令行没有逐工具白名单参数，实际权限边界由
只读沙箱决定。`thinking_level`（思考级别）会映射到 `model_reasoning_effort`（模型推理强度）。

插件提供 `status`、`create`、`enable`、`disable` 和 `config-set` 命令。所有写操作必须显式带
`--confirm`；不要代替用户猜测确认，也不要静默删除历史状态。

Preserve unknown user files. After a write, run `status` again and report validation errors plainly.

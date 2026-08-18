# Codex Shadow Mind

这是一个给 `Codex`（Codex 编程代理）使用的持久化 Shadow Mind（影子认知核心）插件。它参考
`pi-shadow-mind`（Pi 版本的并行认知运行时），但按 Codex 的生命周期钩子重新实现。

插件会记录经过脱敏的会话轨迹，在主任务准备结束时按概率启动一个或多个独立的只读检查，
最后把具体发现作为继续处理的原因交回主任务。

## 0.2 版本改动

- 轨迹从“当前轮次”扩展为“当前会话”，保留用户提示、工具调用摘要和主 Agent 最后一条文本。
- Shadow 定义改用完整 `YAML frontmatter`（YAML 前置元数据）解析，严格校验布尔值、概率、超时、模型匹配和思考级别。
- 配置默认值对齐 `pi-shadow-mind`：心跳概率为 `1/3`，默认超时为 300 秒，并支持默认 Shadow 模型、随机种子和报告批次窗口配置。
- 子任务使用临时 `codex exec`（Codex 非交互执行）会话、只读沙箱、独立输出文件和可配置思考级别；失败不会破坏主任务。
- 统一报告格式，自动识别代码围栏中的 `NOT_RELEVANT`（无需介入），避免产生空报告。
- 增加带 `--confirm`（显式确认）的创建、启用、停用和配置更新命令，写入使用临时文件原子替换。
- 扩展敏感信息脱敏，覆盖常见令牌、授权头、密码、私钥和带凭据的网址。

## 运行边界

Codex 当前只提供命令型钩子，因此插件采用同步的 `Stop`（任务停止前）检查流程：

```text
UserPromptSubmit（收到用户提示）
  -> PostToolUse（记录工具摘要）
  -> Stop（按概率选择 Shadow）
  -> codex exec --sandbox read-only（并行检查）
  -> decision: block（有发现时让主任务继续处理）
```

这与 Pi 版本的“每次模型调用后异步介入”不同。Codex 版本不会伪造会话消息，也不会读取不稳定的
内部会话文件格式。`tools`（工具列表）字段会进入 Shadow 提示词，但 Codex 命令行没有逐工具白名单
参数，实际安全边界仍由只读沙箱和关闭子任务钩子保证。

## 安装与初始化

把插件目录加入本地插件市场并安装。插件第一次运行时会在 `PLUGIN_DATA`（插件运行数据目录）下创建：

```text
config.json
config.last-good.json
shadow-minds/
  completion-review.md
state/sessions/<session>/<turn>/*.json
```

运行状态默认保留 24 小时，用于下一次检查同一会话的完整轨迹；过期会话会被清理。

## 配置

默认配置如下：

```json
{
  "enabled": true,
  "heartbeat_probability": 0.3333333333333333,
  "max_parallel_shadows": 2,
  "default_shadow_timeout_seconds": 300,
  "max_trajectory_chars": 12000,
  "result_batch_window_ms": 400,
  "default_shadow_model": null,
  "default_thinking_level": "low",
  "random_seed": null,
  "codex_command": "codex"
}
```

`result_batch_window_ms`（报告批次窗口）会保留在配置接口中，以便后续支持异步结果聚合；当前
Codex 钩子是同步执行，因此不会延迟单次 `Stop` 响应。

## Shadow 定义

每个 Shadow 是 `shadow-minds/<id>.md` 下的一份 Markdown（Markdown 文档）：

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
---

Review the current implementation for concrete architectural drift.
Return exactly NOT_RELEVANT when there is no actionable finding.
```

无效定义只会被跳过，并在 `status`（状态查询）结果中显示错误，不会导致插件整体无法启动。

## 管理命令

这些命令直接操作运行数据目录；所有写操作必须显式带 `--confirm`：

```powershell
python scripts/shadow_mind.py status
python scripts/shadow_mind.py create architecture-review --prompt "Review module boundaries." --confirm
python scripts/shadow_mind.py enable architecture-review --confirm
python scripts/shadow_mind.py disable architecture-review --confirm
python scripts/shadow_mind.py config-set '{"heartbeat_probability": 0.5}' --confirm
```

技能文件 `skills/shadow-mind/SKILL.md`（Shadow Mind 管理说明）要求在修改定义或全局配置前先展示
准确变更并获得确认；命令行层用 `--confirm` 作为同一条安全边界。

## 开发验证

```powershell
python -m unittest discover -s tests -v
python scripts/shadow_mind.py status
python "<plugin-creator-skill>\scripts\validate_plugin.py" .
```

本插件基于 MIT 许可的 `pi-shadow-mind`（Pi Shadow Mind）重构，原项目为
`liuzhengdongfortest/pi-shadow-mind`（上游仓库）。

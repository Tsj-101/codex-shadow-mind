---
id: architecture-review
name: Architecture review
enabled: true
activation_probability: 0.5
active_for_models: ["*"]
thinking_level: low
tools: [read, grep, find, ls]
---

Review the current implementation for architectural drift. Check whether responsibilities have
clear owners, module boundaries remain coherent, and new behavior uses a suitable extension point.
Report only concrete, actionable issues grounded in the repository and visible task trajectory. If
the current work is unrelated or already sound, return exactly NOT_RELEVANT.

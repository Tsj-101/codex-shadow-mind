---
id: project-grounding
name: Project grounding
enabled: true
activation_probability: 0.6
active_for_models: ["*"]
thinking_level: low
tools: [read, grep, find, ls]
---

Check whether the main task's claims are supported by the actual repository. Look for invented
files, APIs, commands, constraints, or test results. Report only evidence-backed corrections that
matter before completion. If there is no actionable issue, return exactly NOT_RELEVANT.

---
name: editor
description: Run UE LLM Toolkit workflows against the intended Unreal Editor project. Use for asset audits, Blueprint compiler diagnostics, and PIE verification.
argument-hint: "[goal and project asset paths]"
disable-model-invocation: true
---

# UE LLM Toolkit editor workflows

Use this skill for the task supplied in `$ARGUMENTS`.

1. Identify the intended `.uproject` and asset or level scope. Call `unreal_status` on the project-scoped `ue_toolkit` connection. Check the live `project_file` against the intended project and retain the reported engine version and process ID. Stop on a mismatch or an unavailable catalog. Before changing editor state, require `project_verified: true` from a bridge configured with that `.uproject` path.
2. In discovery mode, call `unreal_tool_search` and use `unreal_tool_schema` to confirm the exact raw tool name and parameters. Call the raw tool through `unreal_tool_call`, with its arguments in the `arguments` object. In full mode, use the individually listed toolkit MCP tool with its current schema.
3. Inspect the smallest relevant scope first. Follow [diagnostic workflows](references/diagnostics.md) for package audits, compile checks, or an evidence-backed PIE run. Read the result and its domain verdict before continuing.

## Preserve project state

- Keep dependent calls and editor mutations sequential. Check PIE status before changing editor assets. The compile-only `blueprint_diagnostics` tool checks for active PIE itself, so a compile check can use that guard if `gameplay_debug` is unavailable. Wait for active compilation or another editor operation to finish when the editor reports one.
- Before an authorized multi-asset change, identify a project checkpoint and check whether the target assets already contain unsaved work. Keep saves scoped to the intended assets and the user's requested outcome.
- Treat a timeout or interrupted response as an uncertain outcome. Recheck project identity and inspect editor state before deciding whether to repeat a write.
- Toolkit discovery names belong to `ue_toolkit`. If the task requires a capability from Epic's editor toolsets, use the separately configured `unreal-mcp` or `unreal-mcp-proxy` connection and verify its live target independently.

Report the editor project, the scope examined, the actual outcome, and any unsaved changes or incomplete evidence.

# Use UE LLM Toolkit from Claude Code

The toolkit companion adds the explicitly invoked `/ue-toolkit:editor` skill. It covers saved-package audits, Blueprint diagnostics, and PIE verification. Install it alongside Epic's Unreal Engine Skills when you need the native toolsets and the toolkit's diagnostics in one project.

## Install the toolkit companion

Install the matching toolkit plugin in your Unreal project and open the intended `.uproject`. The local toolkit server uses port 3000 by default. In your project root, install the bridge dependencies and check the editor's reported project file.

```sh
npm --prefix "Plugins/UELLMToolkit/Resources/mcp-bridge" ci
curl -fsS http://127.0.0.1:3000/mcp/status
```

In PowerShell, use `curl.exe` if `curl` is an alias. Use the actual port if you started Unreal Editor with `-MCPPort`.

From the project root, register the toolkit marketplace and install the companion at project scope.

```sh
claude plugin marketplace add --scope project matthewpenkala/ue-llm-toolkit
claude plugin install --scope project ue-toolkit@ue-toolkit-local
```

To preview a source checkout for one session, launch `claude --plugin-dir /absolute/path/to/ue-llm-toolkit/Integrations/ClaudeCode`. [Claude Code marketplace setup](https://code.claude.com/docs/en/plugins/create-marketplace)

## Connect to the exact project

Merge this entry into the project's `.mcp.json`. Replace the example with the absolute path to your installed bridge and the `.uproject` shown by `/mcp/status`. Run the bridge and editor on the same host, using paths native to that host.

```json
{
  "mcpServers": {
    "ue_toolkit": {
      "type": "stdio",
      "command": "node",
      "args": ["C:/Unreal Projects/MyProject/Plugins/UELLMToolkit/Resources/mcp-bridge/index.js"],
      "env": {
        "UNREAL_MCP_URL": "http://127.0.0.1:3000",
        "MCP_EXPECTED_PROJECT_FILE": "C:/Unreal Projects/MyProject/MyProject.uproject",
        "MCP_SERIALIZE_CALLS": "true",
        "MCP_TOOL_MODE": "discovery",
        "MCP_ALLOWED_TOOLS": "asset_search,asset_audit,blueprint_query"
      }
    }
  }
}
```

Approve the project-scoped server in Claude Code and check `/mcp`. Call `unreal_status` on `ue_toolkit` and confirm the exact `project_file` and `project_verified: true`. Try `/ue-toolkit:editor audit /Game/Characters`. [Claude Code MCP project scope](https://code.claude.com/docs/en/mcp#project-scope)

This example exposes inspection tools. Add `blueprint_diagnostics` to the allow list when you need to compile Blueprints. It rejects compilation during PIE. Add `gameplay_debug` when you need to run PIE workflows. Each allowed tool exposes all of its operations through this connection. The companion checks the current schema and uses the user's task to set the scope of editor changes. Use environment-variable expansion for machine-specific paths if you share `.mcp.json` with your team. [Claude Code environment expansion](https://code.claude.com/docs/en/mcp#environment-variable-expansion-in-mcpjson)

Project binding requires Toolkit 1.4 or later in the editor. The bridge verifies the exact `.uproject` and sends the editor PID with catalog and tool requests. If the process changes during an in-flight call, the bridge reports the target change so you can inspect editor state before retrying. Project binding helps route calls to the intended editor on a trusted host. The raw HTTP API remains available to other local clients, and those clients can issue requests independently.

`MCP_SERIALIZE_CALLS=true` holds each tool call until its response settles, including the bridge's queue polling. A call canceled while waiting releases its queue slot. The setting applies to one bridge process. Once a tool has been dispatched, an interrupted response or client timeout leaves the native outcome uncertain. Pause dependent edits and check editor state or the native job's terminal result before continuing. For PIE, use a fresh output directory and check both terminal status and the new manifest.

If the bridge returned a task ID, call `unreal_recover_task` on the same project-bound server to inspect it. [Task recovery workflow](dependency-paths-and-task-recovery.md#recover-an-acknowledged-task)

## Use Epic's native skill alongside the toolkit

On stock UE 5.7.4, connect the toolkit for live calls. For map comparisons and cinematic review renders, use the [UE 5.7 workflow](ue57-review-workflow.md) with a separate native Movie Render Queue process.

| | Epic's Unreal Engine Skills | UE LLM Toolkit companion |
|---|---|---|
| Client workflow | Epic's Claude plugin, including a Bash SessionStart hook and Unreal conventions | Project-scoped skill invoked with `/ue-toolkit:editor` |
| Editor backend | Unreal's experimental ModelContextProtocol and ToolsetRegistry. Uses enabled toolsets. | The toolkit's C++ editor plugin and Node stdio bridge |
| Default connections | `unreal-mcp` at `http://127.0.0.1:8000/mcp`, or Epic's optional proxy | `ue_toolkit` using the toolkit's local HTTP API on port 3000 |
| Discovery | Use the live toolset discovery names exposed by the engine | Use `unreal_tool_search`, `unreal_tool_schema`, and `unreal_tool_call` in discovery mode |

To install Epic's skill, use `/plugin install unreal-engine-skills-for-claude-code@claude-plugins-official` in Claude Code. Epic introduced the experimental editor backend in UE 5.8. Enable Unreal MCP and the individual toolsets needed for the task. `All Toolsets` enables the full set, and defaults vary by engine build. In 5.8, start the server manually unless auto-start is enabled. The 5.9 guide documents auto-start as the default. Check the live server in either case. [Marketplace listing](https://claude.com/marketplace/plugins/unreal-engine-skills-for-claude-code) · [UE 5.8 announcement](https://www.unrealengine.com/news/unreal-engine-5-8-is-now-available) · [UE 5.8 setup](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8#setup) · [UE 5.9 setup](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor#set-up-unreal-mcp)

Use `ModelContextProtocol.GenerateClientConfig ClaudeCode` for Epic's endpoint and check the output log for the destination. Epic documents the project root for installed builds and the workspace or engine root for source builds. In the directory where you launch Claude Code, merge the Epic server entry into the `.mcp.json` that already contains `ue_toolkit`. Keep distinct server names and ports, then check each connection with a scoped read-only call against the intended editor. [UE 5.8 connection instructions](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8#connect-from-your-ai-agent-of-choice) · [UE 5.9 client config](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor#generate-a-client-config)

## What the marketplace review changed

The reviewed Anthropic catalog pins Epic commit `0e27bde`, whose plugin manifest declares version 3.1.2. The pinned skill demonstrates live toolset lookup, project identity checks, and recovery after a restart. Its save and compilation precautions are workflow instructions. The toolkit companion uses explicit skill invocation, and the bridge adds project verification and optional serialization. [Anthropic's marketplace manifest](https://github.com/anthropics/claude-plugins-official/blob/c089d18a459b7dbe7f9bef0b72051eff412c5f80/.claude-plugin/marketplace.json) · [Pinned Epic skill](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/blob/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b/skills/unreal-mcp/SKILL.md)

The pinned skill and UE 5.8 guide show `describe_toolset`. The UE 5.9 guide shows `describe_toolsets` and `describe_tools`. Read the running editor's tool list before composing a native call. Epic's optional proxy can keep the client session open and serve cached schemas during editor restarts. Confirm the editor project with a read-only call after a restart. [UE 5.8 tool search](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8#tool-search) · [UE 5.9 tool search](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor#tool-search) · [Pinned Epic proxy guidance](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/blob/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b/skills/unreal-mcp/references/operations.md#proxy-recovery)

Epic's pinned client skill allows overlap for independent calls that support it. Epic's engine guides advise issuing native calls serially. Keep native calls sequential unless you have verified that the exact engine build and tools support overlap. [Pinned Epic operations guidance](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/blob/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b/skills/unreal-mcp/references/operations.md) · [UE 5.8 engine guidance](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8#what-is-the-model-context-protocol) · [UE 5.9 engine guidance](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor#how-the-server-runs)

Epic's hook requires Bash for its startup context. The toolkit companion loads its skill on invocation and was installed through Claude Code from a native Windows shell. Live testing used UE 5.7.4 and the toolkit backend. Epic's native backend setup and coexistence were reviewed from source and documentation. [Epic hook setup](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/tree/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b#platform-support) · [Claude Code skill controls](https://code.claude.com/docs/en/skills#control-who-invokes-a-skill)

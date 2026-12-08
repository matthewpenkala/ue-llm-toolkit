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

This example exposes inspection tools. Add `blueprint_diagnostics` to the allow list when you need to compile Blueprints. Add `gameplay_debug` when you need to run PIE workflows. Each allowed tool exposes its own operations. The companion checks the current schema and uses the user's task to set the scope of any editor changes.

Project binding requires Toolkit 1.4 or later in the editor. The bridge verifies the exact `.uproject` and sends the editor PID with catalog and tool requests. If the process changes during an in-flight call, the bridge reports the target change so you can inspect editor state before retrying.

`MCP_SERIALIZE_CALLS=true` holds each tool call until its response settles, including the bridge's queue polling. Calls canceled while waiting are skipped. The setting applies to one bridge process. Operations such as PIE sequences can continue after their initiating response, so check their terminal status before issuing a dependent action.

## Use Epic's native skill alongside the toolkit

| | Epic's Unreal Engine Skills | UE LLM Toolkit companion |
|---|---|---|
| Client workflow | Epic's Claude plugin, including a Bash SessionStart hook and Unreal conventions | Project-scoped skill invoked with `/ue-toolkit:editor` |
| Editor backend | Unreal's experimental ModelContextProtocol and ToolsetRegistry. Uses enabled toolsets. | The toolkit's C++ editor plugin and Node stdio bridge |
| Default connections | `unreal-mcp` at `http://127.0.0.1:8000/mcp`, or Epic's optional proxy | `ue_toolkit` using the toolkit's local HTTP API on port 3000 |
| Discovery | Use the live toolset discovery names exposed by the engine | Use `unreal_tool_search`, `unreal_tool_schema`, and `unreal_tool_call` in discovery mode |

To install Epic's skill, use `/plugin install unreal-engine-skills-for-claude-code@claude-plugins-official` in Claude Code. Enable Unreal MCP and its editor toolsets as required by your engine version. Start Epic's server, then use `ModelContextProtocol.GenerateClientConfig ClaudeCode` for Epic's endpoint. Merge the Epic server entry into the project's existing MCP configuration and keep the two server names and ports distinct. Check each connection with a scoped read-only call. [Marketplace listing](https://claude.com/marketplace/plugins/unreal-engine-skills-for-claude-code) · [Epic Unreal MCP](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor)

## What the marketplace review changed

Anthropic's catalog pins Epic v3.1.2 at `0e27bde`. The pinned skill demonstrates live toolset lookup, project identity checks, and recovery after a restart. Its save and compilation precautions are workflow instructions. It calls for sequencing dependent and conflicting operations while allowing independent calls to overlap. The toolkit companion uses an explicit skill invocation, and the bridge adds exact project verification and optional serialization as runtime controls. [Anthropic's marketplace manifest](https://github.com/anthropics/claude-plugins-official/blob/c089d18a459b7dbe7f9bef0b72051eff412c5f80/.claude-plugin/marketplace.json) · [Pinned Epic skill](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/blob/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b/skills/unreal-mcp/SKILL.md) · [Epic operations guidance](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/blob/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b/skills/unreal-mcp/references/operations.md)

The pinned skill shows `describe_toolset`. The 5.9 Unreal MCP documentation describes `describe_toolsets` and `describe_tools`. Read the running editor's tool list before composing a native call. Epic's optional proxy can keep the client session open during editor restarts. Confirm the editor project with a read-only call after a restart. [UE tool search](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor#tool-search) · [Pinned Epic setup and proxy notes](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/blob/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b/skills/unreal-mcp/references/setup.md)

Epic's hook requires Bash for its startup context. The toolkit companion loads its skill on invocation, so its workflow also works from a native Windows shell with Claude Code and Node installed. The project test used UE 5.7.4 and the toolkit backend. Epic's native editor backend requires a supporting engine build. [Epic hook setup](https://github.com/EpicGames/unreal-engine-skills-for-claude-code-plugin/tree/0e27bde2b55c5d3f6948532f4296aaa3654d8f4b#platform-support)

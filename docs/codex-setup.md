# Connect Codex to Unreal Editor

Run Unreal Editor, the toolkit bridge, and Codex's local executor on the same machine. Install the matching toolkit source in your Unreal project, enable the plugin, and open the project in Unreal Editor. Use Node.js 20 or later for the bridge's locked dependencies.

From the project root, install the bridge dependencies. If your editor uses a custom `-MCPPort`, use that port in the status check and config below.

```sh
npm --prefix "Plugins/UELLMToolkit/Resources/mcp-bridge" ci
curl -fsS http://127.0.0.1:3000/mcp/status
```

On Windows PowerShell, use `curl.exe` if `curl` resolves to an alias. Check that `status` is `running` and `projectDirectory` matches your project before connecting Codex.

## Add a project-scoped server

Merge the following into your trusted Unreal project's `.codex/config.toml`. Replace the argument with the absolute path to the installed bridge. The example uses forward slashes for a Windows path and works with spaces.

```toml
[mcp_servers.ue_toolkit]
command = "node"
args = ["C:/Unreal Projects/MyProject/Plugins/UELLMToolkit/Resources/mcp-bridge/index.js"]
env = { UNREAL_MCP_URL = "http://127.0.0.1:3000", MCP_TOOL_MODE = "discovery", MCP_ALLOWED_TOOLS = "asset_search,asset_audit,blueprint_query" }
```

Launch Codex from the trusted project. In the terminal UI, open `/mcp`. On desktop, open **Settings → MCP servers** to inspect the entry. If Codex cannot start `node`, use the absolute executable path for `command`, such as `C:/Program Files/nodejs/node.exe`. [Codex MCP configuration](https://developers.openai.com/codex/mcp)

For a user-global entry instead, use the CLI with the same environment values. Run only one of the two registration methods for this server name.

```sh
codex mcp add ue_toolkit --env UNREAL_MCP_URL=http://127.0.0.1:3000 --env MCP_TOOL_MODE=discovery --env MCP_ALLOWED_TOOLS=asset_search,asset_audit,blueprint_query -- node "C:/Unreal Projects/MyProject/Plugins/UELLMToolkit/Resources/mcp-bridge/index.js"
codex mcp list
```

## Verify using read-only calls

Ask Codex to use `unreal_status` from `ue_toolkit` and report the project directory and engine version. Then ask it to search for a tool that audits Unreal assets, retrieve that tool's schema, and inspect a specific project folder without edits.

Discovery mode exposes `unreal_tool_search`, `unreal_tool_schema`, and `unreal_tool_call`. The search accepts `query` and optional `limit` and `read_only` filters. Schema lookup accepts `name`, and invocation accepts `name` plus optional `arguments`. The bridge allow list accepts exact raw toolkit names such as `asset_audit`. It applies to both discovery and full listings. Omitting `MCP_TOOL_MODE` selects the full catalog. Add individual tools to `MCP_ALLOWED_TOOLS` when your workflow requires them. The allow list scopes this MCP connection.

If tools are missing, confirm the toolkit status URL returns the expected project and that the bridge entry points to the same port. Restart Codex after editing its config.

With Toolkit 1.4 or later, set `MCP_EXPECTED_PROJECT_FILE` in the same environment table to bind calls to the exact `.uproject`. Set `MCP_SERIALIZE_CALLS = "true"` to sequence tool responses through this bridge. The settings work with Codex and Claude Code alike. [Project binding and call order](claude-code-setup.md#connect-to-the-exact-project)

## Use alongside Epic's Unreal MCP

Epic's Unreal MCP is a separate editor plugin with a Streamable HTTP endpoint, normally `http://127.0.0.1:8000/mcp`. When both plugins are available, give them distinct server names and ports. If you already have a Codex config file, merge Epic's server entry into it. Epic documents its Codex config generator as write-once. [Epic's Unreal MCP setup and configuration reference](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor)

```toml
[mcp_servers.epic_unreal]
url = "http://127.0.0.1:8000/mcp"
```

Use `ue_toolkit` for the fork's Blueprint, asset, and PIE diagnostics. Use `epic_unreal` for the official engine toolsets enabled in that editor version. Verify each connection separately using its startup status.

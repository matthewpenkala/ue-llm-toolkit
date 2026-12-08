# macOS setup

Install Xcode and the Unreal Engine version selected by your project. The toolkit uses the editor's loopback HTTP endpoint. Run the CLI or the optional MCP bridge on the same Mac as the editor.

## Install and build

Copy `Plugin/UELLMToolkit/` from this repository to `YourProject/Plugins/UELLMToolkit/`. Copy `Scripts/ue-tool.sh` and `Scripts/json-compact.py` into your project if you want the shell CLI. Keep them in the same directory.

Build your project's editor target in Xcode or with the matching engine installation. Replace the engine version, editor target name, and project path in this example.

```bash
"/Users/Shared/Epic Games/UE_5.7/Engine/Build/BatchFiles/Mac/Build.sh" \
  YourProjectEditor Mac Development -Project="/absolute/path/YourProject.uproject"
```

For a Blueprint-only project, open its `.uproject` and build the plugin if Unreal prompts you. After opening the editor, verify the HTTP endpoint.

```bash
curl -fsS http://127.0.0.1:3000/mcp/status
```

## Shell CLI

```bash
bash Scripts/ue-tool.sh status
bash Scripts/ue-tool.sh help blueprint_query
bash Scripts/ue-tool.sh call asset_search '{"search_term":"Character"}'
```

Run `launch`, `save`, `close`, or `restart` from the project directory or one of its subdirectories. `launch` uses the project's `EngineAssociation` to find a Launcher installation. For a different location or a source build, set `UE_EDITOR` to the UnrealEditor executable inside its `.app` bundle. To use a custom toolkit port, place `--port <number>` before the command.

Install Python 3 for compact output and for verifying project identity and save results during lifecycle operations. Use the scripts and plugin from the same release so the CLI can verify the running editor's PID. `close` and `restart` require a successful save. They refuse while a standalone game is running unless called with `--force`. `--force` also allows terminating that verified editor if it fails to exit gracefully.

## Optional MCP bridge

Install the locked Node.js dependencies from the plugin's `Resources/mcp-bridge` directory with `npm ci`. Register the bridge with the [MCP client configuration](../Plugin/UELLMToolkit/Resources/mcp-bridge/README.md), using an absolute path to `index.js`. If the MCP client lacks the shell's Node.js path, use the absolute path returned by `command -v node`.

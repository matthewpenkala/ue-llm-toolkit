# Research and verification for UE LLM Toolkit 1.3

The 1.2.1 baseline offered a full MCP tool list, individual asset checks, and Blueprint compilation reports reconstructed from node flags. The 1.3 work focuses on finding the right tool, inspecting saved package health, and obtaining compiler diagnostics an editor user can act on.

See [dependency paths and task recovery](dependency-paths-and-task-recovery.md) for the follow-up research and the development branch's verification.

## Sources and choices

The third-party GitHub links below identify source snapshots rechecked on 2026-12-08. The 1.3 release did not record the exact peer-repository revisions originally consulted. The peer implementations illustrate design choices. The experiment measured this toolkit's two configurations on its own live catalog.

- **Progressive discovery.** Epic's Unreal MCP uses a small initial catalog. Claireon combines SQLite text search and embeddings, and Anthropic describes lexical tool retrieval. This fork keeps full mode as the default and offers a five-tool discovery interface. It fetches the live catalog when needed and ranks exact names, operation names, parameter names, and descriptions using the bridge's existing runtime. [Epic Tool Search](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor#tool-search) · [Claireon search design](https://github.com/believer-oss/Claireon/blob/89bee2f4c62d1df625cca71ae66e7c81a415a009/README.md) · [Anthropic tool search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool)
- **Tool contracts.** A queued result now exposes the same payload shape as a synchronous result and carries task metadata separately. Behavior hints support filtering and client UX. The optional raw-name allow list applies at bridge dispatch. [MCP tools specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) · [MCP annotations guidance](https://blog.modelcontextprotocol.io/posts/2026-03-16-tool-annotations/)
- **Package audit.** Epic's documentation establishes the registry model. The PinWright and Claireon implementations show dependency queries and practical traversal controls. This fork pages through saved metadata with a package-name cursor, retains dependency flags, and exposes redirectors and missing hard targets. [Asset Registry](https://dev.epicgames.com/documentation/unreal-engine/asset-registry-in-unreal-engine) · [Reference Viewer](https://dev.epicgames.com/documentation/en-us/unreal-engine/reference-viewer-in-unreal-engine) · [Redirectors](https://dev.epicgames.com/documentation/en-us/unreal-engine/asset-redirectors-in-unreal-engine) · [PinWright asset handler](https://github.com/PinWright/pinwright-ue/blob/8748c63759aaa27bcd06bae571c1dc515e0bab32/Source/PinWright/Private/Handlers/Asset/AssetQueryHandler.cpp) · [Claireon reference tool](https://github.com/believer-oss/Claireon/blob/134a15574b54e73d71164a9af34c81ade2963397/Source/Claireon/Private/Tools/ClaireonTool_AssetReferences.cpp)
- **Compiler checks.** PinWright exposes batch Blueprint compilation, and Unreal-Open-MCP documents compiler failures as diagnostic data. This fork uses Unreal's compiler log, compiles up to 16 named Blueprints, and returns per-asset outcomes with graph and node identity where available. A completed batch can report a failed validation verdict. The tool suppresses automatic saving, and compilation can change in-memory editor state. [PinWright source snapshot](https://github.com/PinWright/pinwright-ue/tree/798a44e90a9cbb9e112b0e707b27e24bac3fb14b) · [Unreal-Open-MCP API](https://github.com/AlexeyPerov/Unreal-Open-MCP/blob/3ccd2d87261b286516fdcceaf576cd93d7650ab2/docs/api.md) · [Epic 5.7 compiler log](https://dev.epicgames.com/documentation/unreal-engine/API/Editor/UnrealEd/FCompilerResultsLog?application_version=5.7) · [Toolkit compiler invocation using `SkipSave`](https://github.com/matthewpenkala/ue-llm-toolkit/blob/9ca670fb241b62735e20969e1fdb007117d45d94/Plugin/UELLMToolkit/Source/UELLMToolkit/Private/BlueprintLoader.cpp#L179)
- **Client setup.** The Codex guide uses trusted project-scoped stdio configuration and gives Epic's separate Streamable HTTP server a distinct name and port. GitHub Actions runs bridge and CLI checks on hosted runners. [Codex MCP guide](https://developers.openai.com/codex/mcp) · [Epic Unreal MCP setup](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor)

## Try the native tools

Use these payloads with the raw CLI or as the `arguments` to `unreal_tool_call` after looking up each tool's live schema.

```bash
bash Scripts/ue-tool.sh call asset_audit '{"folder_path":"/Game","limit":20,"dependency_limit":40}'
bash Scripts/ue-tool.sh call blueprint_diagnostics '{"asset_paths":["/Game/Blueprints/BP_Player"],"max_messages_per_asset":10}'
```

`asset_audit` reports direct saved dependencies. Set `include_soft` to include soft references and use `next_after_package` as `after_package` on the next request. The cursor is deterministic while the registry data is stable. Each page can revisit the selected metadata scope. Check registry readiness and truncation indicators before treating a page as a complete inventory.

`blueprint_diagnostics` expects explicit project Blueprint paths. Inspect `data.pass` and per-asset outcomes to check the compile verdict. The tool runs in-editor and declines calls during Play In Editor.

## Catalog experiment

Both approaches used the same live catalog, query normalization, and tie-breaking. The name-only comparison used tool names as the only ranking field. The 12 phrases cover asset audits, Blueprint diagnostics, widgets, PIE, profiler data, references, logs, retargeting, and actors.

| Measurement | Name-only search or full listing | Weighted search or discovery listing |
|---|---:|---:|
| Intended tool ranked first | 3 of 12 | 10 of 12 |
| Intended tool in first three | 5 of 12 | 12 of 12 |
| Tools in initial MCP listing | 49 | 5 |
| JSON bytes in initial listing | 142,838 | 2,548 |

The compact listing used 98.2% fewer JSON bytes in this run. One asset audit search and its schema lookup used another 3,376 bytes combined. These are serialized SDK response sizes on one project and a small, hand-labeled query set. Model token counts, retrieval quality on unseen requests, and savings over a long session may differ.

To repeat the comparison, start an editor with the toolkit enabled, enter the installed bridge directory, and run `npm ci` followed by `node bench/catalog.mjs`. Set `UNREAL_MCP_URL` for a custom loopback port. The benchmark lists both MCP catalogs and prints each query's target and ranking. The full listing comprises 47 native editor tools and two bridge tools. The 12 queries were hand-labeled for this catalog and can favor names and operations known to the authors. Treat the ranking measurements as an engineering comparison for this sample.

## Verification

- Windows UE 5.7.4 compiled and linked the editor plugin. All 272 native tests passed. Asset fixtures covered pagination, redirectors, typed hard dependencies, and a missing package the registry still remembered. Blueprint fixtures covered invalid inputs, a real compiler error with graph and node identity, valid and missing assets, and autosave suppression with dirty packages.
- A real MCP stdio client discovered and invoked both new tools through the native task queue. A Blueprint saved in the scratch project appeared in the package audit and passed the diagnostic compile.
- All nine bridge tests passed on Node 20 and 24. Five Python/Git Bash tests passed on Windows. The locked production dependency audit reported zero known vulnerabilities at verification time.
- Native compatibility on UE 5.6, UE 5.8, UE 5.9 Preview, macOS, and Linux requires testing with those engines and platforms. [Epic 5.8.4 hotfix](https://forums.unrealengine.com/t/5-8-4-hotfix-released/2842775) · [Epic 5.9 Preview 2](https://forums.unrealengine.com/t/preview-2-unreal-engine-5-9-preview/2852840)

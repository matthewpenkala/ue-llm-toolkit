# Saved dependency paths and editor task recovery

## Trace a package reference

Use `asset_reference_path` to find the saved dependency chain from a map or asset package to another package. Pass long package names, such as `/Game/Maps/Harbor`. In discovery mode, look up its live schema and pass the same argument object to `unreal_tool_call`.

```bash
bash Scripts/ue-tool.sh call asset_reference_path '{"from_package":"/Game/Maps/Harbor","to_package":"/Game/Materials/M_Dock"}'
```

The tool starts at a saved package and follows typed package edges without loading assets. It searches hard dependencies by default. Set `include_soft` when a soft reference is relevant. A missing target can appear at the end of a witnessed chain, which helps explain a broken reference. Each hop records its hard, game, and build flags. Use `target_availability` alongside the chain and `asset_audit` for a package's other saved dependencies and redirectors.

| Status | Meaning |
|---|---|
| `found` | The registry supplied a path. When `shortest_path_confirmed` is true, the result is shortest under the selected filters and registry evidence. |
| `not_found` | The eligible traversed package graph was exhausted without reaching the target. Runtime references and config references are outside this saved-package inspection. |
| `incomplete` | Registry gathering, unavailable intermediate evidence, or a search budget prevented a conclusive result. Inspect `registry_gathering`, `limits_reached`, and the missing metadata fields. |

Budgets are `max_depth` (8 by default, up to 32), `max_packages` (128, up to 512), and `max_edges` (2,048, up to 8,192). Increase a reached budget or narrow the diagnosis to a known intermediate package. Use the existing direct referencer and audit tools for questions about immediate edges. [Epic Reference Viewer, UE 5.7](https://dev.epicgames.com/documentation/unreal-engine/reference-viewer-in-unreal-engine?application_version=5.7#search-panel) · [Asset Registry inputs](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/AssetRegistry?application_version=5.7#unreal.AssetRegistry.get_dependencies)

## Recover an acknowledged task

With `MCP_EXPECTED_PROJECT_FILE` configured, both full and discovery mode expose `unreal_recover_task`. When a queued editor call loses tracking after Unreal acknowledged it, the bridge includes `task.task_id` in the structured error. Clients that requested progress may also see the acknowledgement there. Pass the ID to `unreal_recover_task` on the same bridge.

```json
{ "task_id": "<task_id returned by the bridge>" }
```

Recovery checks the expected project, original editor PID, and the task and tool identities reported by the editor. It can report a pending or running task or retrieve the available result of a terminal task. It performs status and result queries only. The bridge remembers at most 128 acknowledged submissions in memory. Recovery ends when the bridge or editor restarts, when the acknowledgement is evicted, or when Unreal no longer has the task record.

A lost submission response may leave the bridge without an acknowledged ID. A disconnected client may also miss the receipt. In those cases, inspect the editor state or a workflow's fresh output before deciding whether a retry is appropriate. The HTTP deadline covers the response body, including cases where the transport delays reporting an aborted read. A generic `task_submit` can execute a modifying tool. Its catalog entry carries conservative annotations even when the bridge connects to an older toolkit that labeled it read-only. [MCP progress](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/progress) · [MCP tool annotations](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#tool) · [UE-MCP flow results](https://ue-mcp.com/docs/flows)

## Research decisions

- PinWright shows a breadth-first asset graph, and UEAgent exposes reference chains. The implementation here adds a bounded path query to the toolkit's existing package-availability diagnostics. The distinction between a witnessed path, an exhausted graph, and limited evidence is part of the tool result. [PinWright breadth-first traversal](https://github.com/PinWright/pinwright-ue/blob/798a44e90a9cbb9e112b0e707b27e24bac3fb14b/Source/PinWright/Private/Handlers/Asset/AssetMetadataHandler.cpp#L600) · [UEAgent reference path](https://carlxsmg.github.io/UEAgent/tools/Asset/#get_reference_path)
- UE-MCP records step results and uncertain mutations. EngineWire documents retrieving a long-running task by ID, and UEMCP-OpenSource reports explicit unavailable capabilities. The toolkit uses its existing native task IDs and project binding to recover a result, with no new package dependency or persistent journal. [UE-MCP mutation journal](https://ue-mcp.com/docs/mutation-journal) · [EngineWire task lookup](https://enginewire.dev/docs/troubleshooting#calls-fail-or-run-long) · [Pinned UEMCP capabilities](https://github.com/KyuuKyuuStone/UEMCP-OpenSource/blob/01ee89f7a3c2796890ad594f706abd326cc0939f/README.md)
- The originally integrated upstream and fork refs were rechecked alongside GitHub-listed forks and upstream pull requests. The alternate UE 5.8 batch retarget API in Getty's branch remains a candidate for a native 5.8 comparison. The current Windows UE 5.7.4 build is the verified editor baseline. [Upstream pull requests](https://github.com/ColtonWilley/ue-llm-toolkit/pulls) · [Getty source comparison](https://github.com/Getty/ue-llm-toolkit/commit/9fc7d4f50e7d47f9753be1b74253d16b3f53634b)
- The GitHub v1.4.0 ZIP is the source snapshot for that tag. Use the current source tree or its exact commit for these changes. Keep native compiler and editor evidence separate from the hosted bridge and CLI jobs. [Tagged source release](https://github.com/matthewpenkala/ue-llm-toolkit/releases/tag/v1.4.0) · [Example isolated Unreal workflow](https://github.com/NightVibes33/UnrealMCP/blob/8ebe5063093f53bb8b8e63f6e750592fe01fc013/.github/workflows/unreal-engine-validation.yml) · [Epic binary versioning](https://dev.epicgames.com/documentation/unreal-engine/how-to-version-binaries-in-unreal-engine)

## Verification

- Built the project Editor target on Windows UE 5.7.4, changelist `51494982`, module BuildId `47537391`. All 274 native automation tests passed, including 16 that reported warnings. The new tests covered deterministic ties, hard and soft edges, cycles, all three budgets, and a saved redirector with a missing target.
- A live, project-bound SDK client traced a saved map through `/Engine/BasicShapes/Sphere` to `/Engine/EngineMaterials/DefaultMaterial`. Independent direct-edge queries confirmed the two-hop witness, and a smaller package budget produced `incomplete`. A second bridge stopped polling an acknowledged read-only task and then recovered its completed result by ID. The editor log recorded one dispatch for that ID.
- The local Node suite checks bridge behavior and the Python suite checks the CLI with Git Bash on Windows. Native editor validation for other engine versions and operating systems remains open.

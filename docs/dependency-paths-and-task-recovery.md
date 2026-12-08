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
| `incomplete` | Registry readiness, unavailable intermediate evidence, or a search budget prevented a conclusive result. See the readiness fields and `limits_reached`. |

For a conclusive graph search, the asset registry must have requested a full search (`registry_search_all_requested`), be idle (`registry_gathering: false`), and be configured to gather dependency records (`dependency_gathering_enabled`). A package that appears only as a reference from another package does not provide its own adjacency. The tool reports attempted expansions without indexed data in `missing_dependency_records`. A witnessed path can still be useful when `shortest_path_confirmed` is false. [Epic UE 5.7 registry readiness API](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/AssetRegistry?application_version=5.7#unreal.AssetRegistry.is_search_all_assets)

Budgets are `max_depth` (8 by default, up to 32), `max_packages` (128, up to 512), and `max_edges` (2,048, up to 8,192). Unreal's registry materializes the complete adjacency for a package before the tool can apply the edge budget. Increase a reached budget or narrow the diagnosis to a known intermediate package. Use the existing direct referencer and audit tools for immediate edges. [Epic Reference Viewer, UE 5.7](https://dev.epicgames.com/documentation/unreal-engine/reference-viewer-in-unreal-engine?application_version=5.7#search-panel) · [Asset Registry inputs](https://dev.epicgames.com/documentation/en-us/unreal-engine/python-api/class/AssetRegistry?application_version=5.7#unreal.AssetRegistry.get_dependencies)

## Recover an acknowledged task

With `MCP_EXPECTED_PROJECT_FILE` configured, both full and discovery mode expose `unreal_recover_task`. When a queued editor call loses tracking after Unreal acknowledged it, the bridge includes `task.task_id` in the structured error. Clients that requested progress may also see the acknowledgement there. Pass the ID to `unreal_recover_task` on the same bridge.

```json
{ "task_id": "<task_id returned by the bridge>" }
```

Project-bound polling and recovery both check the task and tool identities from the verified editor process. Recovery can report a pending or running task or retrieve the available result of a terminal task. It performs status and result queries only. A mismatched status or result leaves the original receipt available and the outcome unknown to the bridge. The bridge remembers at most 128 acknowledged submissions in memory. Recovery ends when the bridge or editor restarts, when the acknowledgement is evicted, or when Unreal no longer has the task record.

A lost submission response may leave the bridge without an acknowledged ID. A disconnected client may also miss the receipt. In those cases, inspect the editor state or a workflow's fresh output before deciding whether a retry is appropriate. The HTTP deadline covers the response body, including cases where the transport delays reporting an aborted read. A generic `task_submit` can execute a modifying tool. Its catalog entry carries conservative annotations even when the bridge connects to an older toolkit that labeled it read-only. [MCP progress](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/progress) · [MCP tool annotations](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#tool) · [UE-MCP flow results](https://ue-mcp.com/docs/flows)

## Research decisions

- PinWright shows a breadth-first asset graph, and UEAgent exposes reference chains. The implementation here adds a bounded path query to the toolkit's existing package-availability diagnostics. The distinction between a witnessed path, an exhausted graph, and limited evidence is part of the tool result. [PinWright breadth-first traversal](https://github.com/PinWright/pinwright-ue/blob/798a44e90a9cbb9e112b0e707b27e24bac3fb14b/Source/PinWright/Private/Handlers/Asset/AssetMetadataHandler.cpp#L600) · [UEAgent reference path](https://carlxsmg.github.io/UEAgent/tools/Asset/#get_reference_path)
- UE-MCP Flows returns per-step results, and its separate Mutation Journal records grouped calls declared as mutations or of unknown effect. EngineWire documents task lookup by ID. UEMCP-OpenSource reports when an optional capability is unavailable. The toolkit uses its existing native task IDs and project binding to recover a result within the lifetime of the bridge and editor processes. [UE-MCP Flows](https://ue-mcp.com/docs/flows) · [UE-MCP Mutation Journal](https://ue-mcp.com/docs/journal) · [EngineWire task lookup](https://enginewire.dev/docs/troubleshooting#calls-fail-or-run-long) · [Pinned UEMCP capabilities](https://github.com/KyuuKyuuStone/UEMCP-OpenSource/blob/01ee89f7a3c2796890ad594f706abd326cc0939f/README.md)
- On 2026-12-08, GitHub listed 27 forks including this one and 11 upstream pull requests across all states. These counts describe the visible GitHub network. Getty's comparison switches the 5.8 code path to `RunBatchRetarget`. That change remains a candidate for a native 5.8 comparison with the existing retarget path on project fixtures. [Upstream forks](https://github.com/ColtonWilley/ue-llm-toolkit/forks) · [Upstream pull requests](https://github.com/ColtonWilley/ue-llm-toolkit/pulls?q=is%3Apr) · [Getty source comparison](https://github.com/Getty/ue-llm-toolkit/commit/9fc7d4f50e7d47f9753be1b74253d16b3f53634b) · [Epic `RunBatchRetarget`](https://dev.epicgames.com/documentation/unreal-engine/API/Plugins/IKRigEditor/UIKRetargetBatchOperation/RunBatchRetarget?application_version=5.8)
- The GitHub v1.4.0 ZIP points to `041afc8`, before these changes. Use a source checkout containing the desired commit. [Tagged source release](https://github.com/matthewpenkala/ue-llm-toolkit/releases/tag/v1.4.0) · [Epic binary versioning](https://dev.epicgames.com/documentation/unreal-engine/how-to-version-binaries-in-unreal-engine)

## Reproduce the live check

Open a scratch project with the current native plugin and let the editor finish indexing. Supply a saved source and a target reachable through exactly two hard dependencies, with no direct hard edge. The verification fixture uses a map at `/Game/ReviewFixture/ReviewMap` with a stock sphere, whose mesh references `/Engine/EngineMaterials/DefaultMaterial`. Run this from the bridge directory. Set `UNREAL_MCP_URL` if the scratch editor listens on a custom loopback port.

```bash
npm ci
node bench/task-recovery.mjs '/absolute/path/Verify.uproject' \
  /Game/ReviewFixture/ReviewMap /Engine/EngineMaterials/DefaultMaterial
```

The script checks both hops against direct package audits, forces a package-budget result, then lets a bridge stop waiting before recovering the same receipt. It uses discovery mode by default. Set `MCP_TOOL_MODE=full` to repeat through the direct tool interface. To verify dispatch count independently, search the scratch editor's fresh log for `Task started: <task_id>` using the recovered ID printed by the script. Expect one matching dispatch.

## Verification

- The follow-up rebuilt the Windows UE 5.7.4 Editor target with changelist `51494982` and module BuildId `47537391`. All 275 native automation tests passed, including 16 that reported warnings. The three affected tests reported zero warnings. They covered deterministic traversal and budgets, an on-disk but unindexed target, a saved redirector with a missing target, and task cancellation and timeout ordering.
- In both discovery and full mode, the checked-in live check traced the same two-hop saved path and reported `incomplete` after reducing the package budget. Each mode recovered the result for its own acknowledged receipt after polling stopped. The fresh editor log recorded one dispatch for each recovered ID.
- Node 20 and 24 each passed 28 local bridge checks. The Windows Python suite passed 15 CLI and render-companion tests. The prior hosted run at `655af25` passed all five tooling jobs. These hosted jobs run without Unreal. Native editor validation for other engine versions and operating systems remains open. [Hosted run for `655af25`](https://github.com/matthewpenkala/ue-llm-toolkit/actions/runs/48126558820) · [Example isolated Unreal workflow](https://github.com/NightVibes33/UnrealMCP/blob/8ebe5063093f53bb8b8e63f6e750592fe01fc013/.github/workflows/unreal-engine-validation.yml)

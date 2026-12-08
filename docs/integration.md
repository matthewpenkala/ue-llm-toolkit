# Fork integration

UE LLM Toolkit 1.2 combines the six forks shown in the original comparison with the MIT-licensed upstream. The integration preserves original Git history and source attribution where changes can be applied cleanly. Overlapping patches share one implementation.

## What each source contributed

| Source | Integrated changes |
|---|---|
| [ColtonWilley at `9f6a0f7`](https://github.com/ColtonWilley/ue-llm-toolkit/commit/9f6a0f7930db4751d915b8f6f1a87e809895791e) | Base plugin, HTTP API, and the UE 5.6 compatibility guards. |
| [EvoPulseGaming docs branch at `50a4b5f`](https://github.com/EvoPulseGaming/ue-llm-toolkit/commit/50a4b5f) | Project-generated domain docs under `Docs/UnrealClaude/`, with discovery and refresh support for the older `domains/` layout. Its Blueprint implementation shares ancestry with oxelverse's and is represented by the newer branch. |
| [GitSpens at `640bd1f`](https://github.com/GitSpens/ue-llm-toolkit/commit/640bd1f) | Scene analysis and PIE performance sampling. The integrated profiler supports explicit stop, bounded sampling, and per-session reports. Scene rankings and viewport correlations are estimates. |
| [grantbolton at `97480ca`](https://github.com/grantbolton/ue-llm-toolkit/commit/97480ca) | Graph inspection and editing, including typed custom events, component getters and bound events, connection checks, and execution tracing. |
| [innerdaze at `ce28589`](https://github.com/innerdaze/ue-llm-toolkit/commit/ce28589) | PIE marks, assertions and verdicts, safer package rename and folder filtering, widget class lookup, and structured warnings for ignored request fields. |
| [oxelverse-stack Blueprint review at `5690f6f`](https://github.com/oxelverse-stack/ue-llm-toolkit/commit/5690f6f) and [UE 5.8 at `5bd8700`](https://github.com/oxelverse-stack/ue-llm-toolkit/commit/5bd8700) | Recursive Blueprint default inspection with bounded output, nested edits, and shared UE 5.8 JSON, RigVM, and retarget compatibility. |
| [reality-adventures-as UE 5.9 preview at `5b4889f`](https://github.com/reality-adventures-as/ue-llm-toolkit/commit/5b4889f) and [widget transforms at `6c544f2`](https://github.com/reality-adventures-as/ue-llm-toolkit/commit/6c544f2) | macOS editor discovery and clipboard support, UE 5.8 and 5.9 preview compile fixes, commandlet startup behavior, CLI save reporting, collapsed-graph and component lookup, and UMG render transformation. |
| [Getty descriptor PR](https://github.com/ColtonWilley/ue-llm-toolkit/pull/14) and [sbrandler2008 macOS branch](https://github.com/sbrandler2008/ue-llm-toolkit/tree/mac-support) | Source builds use the project engine instead of prompting for a hard-pinned engine version. The descriptor declares Interchange and Mesh Modeling Toolset dependencies. |

The editor retains confirmation for script execution. The repository carries portable plugin code and documentation. Project-specific vendoring, automatic creation of project instruction files, and innerdaze's experimental generic Epic toolset adapter were excluded. For Epic's separate experimental MCP implementation, see the [UE 5.8 release announcement](https://www.unrealengine.com/news/unreal-engine-5-8-is-now-available).

The optional stdio bridge uses a pinned MCP SDK and lockfile. It discovers the editor's tools, preserves synchronous calls for older editors, and avoids retrying a submission when a response was interrupted. The HTTP routes accept loopback native clients. CLI close and restart verify the responding editor's project and process before acting.

## Validation

| Target | Coverage |
|---|---|
| Windows, UE 5.7.4 | Native C++ build. All 263 Unreal automation tests passed, including 16 that emitted warnings while exercising failure paths. A live HTTP smoke check discovered 45 tools, analyzed a scene, queried profiler status, and checked JSON handling. The DataValidation commandlet exited successfully and skipped server startup. |
| Windows, Git Bash | Shell syntax and CLI lifecycle checks with loopback fixtures. |
| Node.js 24 on Windows | Clean install from the lockfile, three passing stdio bridge tests, and zero known vulnerabilities reported by the production dependency audit. |
| UE 5.6 and 5.8 | Compatibility code and fork changes are present. Separate engine installations are required for validation. |
| UE 5.9 preview | Preview source compatibility patches are present. This is an experimental target. |
| macOS and Linux | Source targets with no native build or runtime verification for this revision. |

Run plugin automation from Unreal's Session Frontend or use `Automation RunTests UELLMToolkit+UnrealClaude` from an isolated editor. Both prefixes include tests shipped with the plugin. In `Plugin/UELLMToolkit/Resources/mcp-bridge`, run `npm ci` followed by `npm test` to verify the stdio bridge independently.

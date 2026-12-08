# UE LLM Toolkit — Domain Knowledge System

Operational knowledge for working effectively with UE 5.7 projects through the plugin.

## Module Table

| Module | Scope |
|--------|-------|
| code | C++ gameplay — headers, components, CMC, build strategy |
| blueprints | Blueprint graphs, AnimBP, state machines, blend spaces |
| assets | FBX import, retargeting, skeleton, visual inspection |
| debug | PIE automation, input injection, output log, diagnostics |
| tooling | Plugin architecture, extension patterns, known gotchas |
| meta | Domain system guide, loading instructions |

## When to Load

Load domains based on the task at hand — not all at once.

| Task Type | Domains |
|-----------|---------|
| C++ gameplay code | code |
| Blueprint/AnimBP editing | blueprints |
| Asset import, retarget, inspect | assets |
| PIE testing, input sequences | debug |
| Plugin extension, new tools | tooling |
| First time setup | meta |

## Relationship to `contexts/`

- **`contexts/`** = UE 5.7 API reference (class hierarchies, method signatures, property specifiers)
- **`domains/`** = Operational knowledge (how to accomplish tasks, what to avoid, proven patterns)

They complement each other. Load API context when you need class/method details; load domains when you need workflow guidance.

## Loading Domains

**Claude Code**: `Read` the domain file directly:
```
Read domains/code.md
```

**MCP bridge**: Use `unreal_get_ue_context` with domain keywords — the context loader resolves domain files alongside API contexts.

## Project Domains

The domain system supports two layers:

```
Plugin domains (general UE 5.7)        Project domains (new project layout)
Resources/domains/code.md         +    MyProject/Docs/UnrealClaude/code.md
Resources/domains/blueprints.md   +    MyProject/Docs/UnrealClaude/blueprints.md
Resources/domains/assets.md       +    MyProject/Docs/UnrealClaude/assets.md
                                       MyProject/Docs/UnrealClaude/combat.md
```

Load the plugin domain first, then load the project file from `Docs/UnrealClaude/` or its counterpart in `domains/`. A project can also define its own domains, such as `combat.md`.

### Generating Project Domains

Tell your AI:
```
prep one time init
```

The scan procedure in `Plugins/UELLMToolkit/Resources/prep-init-guide.md` writes four domain files (code, blueprints, assets, debug) to `Docs/UnrealClaude/` for new projects and preserves the `domains/` layout in existing projects. Run it with the editor and plugin loaded. Re-run after major project changes.

# Editor diagnostic workflows

Use the live schema before passing optional arguments. The examples show raw toolkit names and argument objects.

## Audit asset dependencies

Call `asset_audit` with a specific package or bounded folder scope. Example folder arguments are `{"folder_path":"/Game/Characters","limit":20,"dependency_limit":40}`. Set `include_soft` when the task needs soft references.

- Record whether `registry_gathering` is true and which packages report `dependencies_truncated`. Describe the audit as partial when either limits the evidence.
- If another page is needed, use the returned `next_after_package` as `after_package` with the original scope and options. A stable registry is necessary for consistent pages.
- Use the package and dependency records to separate redirectors and missing hard targets. The audit describes saved metadata and package availability. Keep diagnosis read-only unless the user requested repairs.

## Check Blueprint compilation

Use `blueprint_query` to inspect a scoped Blueprint when context is needed. Call `blueprint_diagnostics` with explicit paths, such as `{"asset_paths":["/Game/Blueprints/BP_Player"],"max_messages_per_asset":10}`.

A completed call can report `data.pass: false`. Read each asset's outcome, warnings and errors, and graph or node identifiers when available. Compilation may change in-memory editor state. The diagnostics call disables autosave. Report truncated diagnostics and inspect the affected graph before proposing further changes.

## Verify a PIE result

Check `gameplay_debug` with `{"operation":"pie_status"}` before starting a sequence. Establish what the test is intended to prove and confirm its level and inputs. For an authorized test, use `run_sequence` with a bounded step list, a finite `max_duration_ms`, and explicit assertions where applicable. Only start it against the intended idle editor session. A queued or started response confirms scheduling. Poll `sequence_status` for `completed` or `failed`, then verify `data.verdict`, the assertion results, and the `manifest_path` returned when the sequence started. Preserve `unverified` for a run without assertions.

Report any assertion failures or missing artifacts. Stop only PIE sessions created for the current task.

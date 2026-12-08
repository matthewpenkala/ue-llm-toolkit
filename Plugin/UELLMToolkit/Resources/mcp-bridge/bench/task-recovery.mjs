import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { loadExpectedProject } from "../editor-target.js";

const [project, from, to, ...extra] = process.argv.slice(2);
if (!project || project === "--help" || !from || !to || extra.length) {
  console.error("Usage: node bench/task-recovery.mjs <absolute .uproject> <source package> <two-hop target package>");
  console.error("Set UNREAL_MCP_URL for a custom loopback port and MCP_TOOL_MODE=full for direct tool calls.");
  process.exit(project === "--help" ? 0 : 2);
}
const origin = process.env.UNREAL_MCP_URL || "http://127.0.0.1:3000";
const mode = process.env.MCP_TOOL_MODE || "discovery";
assert(["discovery", "full"].includes(mode), "MCP_TOOL_MODE must be discovery or full");
await loadExpectedProject(project, origin);

async function withBridge(asyncTimeout, pollInterval, check) {
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("../index.js", import.meta.url))],
    env: {
      UNREAL_MCP_URL: origin,
      MCP_EXPECTED_PROJECT_FILE: project,
      MCP_TOOL_MODE: mode,
      MCP_ALLOWED_TOOLS: "asset_reference_path,asset_audit",
      MCP_SERIALIZE_CALLS: "true",
      MCP_ASYNC_ENABLED: "true",
      MCP_REQUEST_TIMEOUT_MS: "7000",
      MCP_ASYNC_TIMEOUT_MS: String(asyncTimeout),
      MCP_POLL_INTERVAL_MS: String(pollInterval),
    },
  });
  const client = new Client({ name: "toolkit-task-recovery-smoke", version: "1.0.0" });
  try {
    await client.connect(transport);
    return await check(client);
  } finally {
    await client.close();
  }
}

function verifiedResult(result) {
  assert(!result.isError, result.structuredContent?.message || JSON.stringify(result.content));
  return result.structuredContent;
}

function tool(name, args) {
  return mode === "full"
    ? { name: `unreal_${name}`, arguments: args }
    : { name: "unreal_tool_call", arguments: { name, arguments: args } };
}

function trace(maxPackages) {
  return tool("asset_reference_path", { from_package: from, to_package: to, max_packages: maxPackages });
}

async function hardDependencies(client, packagePath) {
  const audit = await client.callTool(tool("asset_audit", { package_path: packagePath, dependency_limit: 200 }));
  const [record] = verifiedResult(audit).data.packages;
  assert.equal(record.dependencies_truncated, false, `Truncated direct evidence for ${packagePath}`);
  return new Set(record.dependencies.filter((edge) => edge.hard).map((edge) => edge.package));
}

const evidence = await withBridge(12000, 30, async (client) => {
  const status = verifiedResult(await client.callTool({ name: "unreal_status" }));
  assert.equal(status.project_verified, true);
  const found = verifiedResult(await client.callTool(trace(128))).data;
  assert.equal(found.status, "found");
  assert.equal(found.shortest_path_confirmed, true);
  assert.equal(found.path.length, 3, "Expected a two-hop witness for this fixture");
  const [, middle] = found.path;
  assert.deepEqual(found.path, [from, middle, to]);
  const direct = await hardDependencies(client, from);
  assert(!direct.has(to), "The direct audit reported a shorter hard dependency");
  assert(direct.has(middle), "The direct audit did not corroborate the first hop");
  assert((await hardDependencies(client, middle)).has(to), "The direct audit did not corroborate the second hop");

  const limited = verifiedResult(await client.callTool(trace(1))).data;
  assert.equal(limited.status, "incomplete");
  assert.equal(limited.shortest_path_confirmed, false);
  assert(limited.limits_reached.includes("max_packages"));
  return { engine: status.engine, pid: status.process_id, path: found.path, capped_status: limited.status };
});

const recovered = await withBridge(1400, 2400, async (client) => {
  const status = verifiedResult(await client.callTool({ name: "unreal_status" }));
  assert.equal(status.process_id, evidence.pid);
  const progress = [];
  const stopped = await client.callTool(trace(128), undefined, { onprogress: (report) => progress.push(report) });
  assert.equal(stopped.isError, true);
  assert.match(stopped.structuredContent?.message || "", /stopped waiting/);
  const receipt = stopped.structuredContent.task;
  assert.equal(receipt.tool_name, "asset_reference_path");
  assert(progress.some((report) => report.progress === 0 && report.message.includes(receipt.task_id)));

  const request = { name: "unreal_recover_task", arguments: { task_id: receipt.task_id } };
  const deadline = performance.now() + 10000;
  let result = verifiedResult(await client.callTool(request));
  while (["pending", "running"].includes(result.task?.status) && performance.now() < deadline) {
    await delay(100);
    result = verifiedResult(await client.callTool(request));
  }
  assert.equal(result.task.task_id, receipt.task_id);
  assert.equal(result.task.status, "completed");
  assert.deepEqual(result.data.path, evidence.path);
  return { task_id: result.task.task_id, status: result.task.status };
});

console.log(JSON.stringify({ mode, ...evidence, recovered }, null, 2));

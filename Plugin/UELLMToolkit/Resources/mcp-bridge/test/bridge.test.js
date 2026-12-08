import assert from "node:assert/strict";
import { mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { executeUnrealToolAsync } from "../lib.js";
import { createCallQueue, loadExpectedProject, verifyEditorTarget } from "../editor-target.js";
import { createTaskRecovery } from "../task-recovery.js";

async function serve(t, handler) {
  const server = createServer(handler);
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  t.after(() => {
    server.closeAllConnections();
    return new Promise((resolve) => server.close(resolve));
  });
  return `http://127.0.0.1:${server.address().port}`;
}

function json(response, data, status = 200) {
  response.writeHead(status, { "Content-Type": "application/json" });
  response.end(JSON.stringify(data));
}

async function projectFixture(t) {
  const directory = await mkdtemp(join(tmpdir(), "ue-toolkit-test-"));
  const files = ["Selected Project.uproject", "Other Project.uproject"].map((file) => join(directory, file));
  t.after(() => rm(directory, { recursive: true }));
  await Promise.all(files.map((file) => writeFile(file, "{}")));
  return Promise.all(files.map((file) => realpath(file)));
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

async function connectBridge(t, unrealMcpUrl, options = {}) {
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("../index.js", import.meta.url))],
    env: { UNREAL_MCP_URL: unrealMcpUrl, MCP_POLL_INTERVAL_MS: "1", ...options },
    stderr: "pipe",
  });
  const client = new Client({ name: "bridge-test", version: "1.0.0" });
  t.after(() => client.close());
  await client.connect(transport);
  return client;
}

test("stdio bridge lists and calls a tool through the editor queue", { timeout: 8000 }, async (t) => {
  const requests = [];
  const unrealMcpUrl = await serve(t, async (request, response) => {
    const body = [];
    for await (const chunk of request) body.push(chunk);
    const args = body.length ? JSON.parse(Buffer.concat(body).toString()) : undefined;
    requests.push({ path: request.url, args });
    switch (request.url) {
      case "/mcp/status":
        return json(response, { status: "running", projectName: "Fixture", engineVersion: "5.7.4" });
      case "/mcp/tools":
        return json(response, { tools: [{ name: "asset_search", description: "Find assets", parameters: [] }] });
      case "/mcp/tool/task_submit":
        return json(response, { success: true, data: { task_id: "test-task" } });
      case "/mcp/tool/task_status":
        return json(response, { success: true, data: { status: "completed" } });
      case "/mcp/tool/task_result":
        return json(response, {
          success: true,
          message: "Assets found",
          data: {
            task_id: "test-task", tool_name: "asset_search", status: "completed",
            success: true, message: "Assets found", data: { assets: ["/Game/Fixture"] },
          },
        });
      default:
        return json(response, { success: false }, 404);
    }
  });

  const client = await connectBridge(t, unrealMcpUrl);
  const tools = await client.listTools();
  assert.ok(tools.tools.some((tool) => tool.name === "unreal_asset_search"));
  const result = await client.callTool({ name: "unreal_asset_search", arguments: { name: "Fixture" } });
  assert.equal(result.isError, false);
  assert.match(result.content[0].text, /\/Game\/Fixture/);
  assert.deepEqual(result.structuredContent.data, { assets: ["/Game/Fixture"] });
  assert.equal(result.structuredContent.task.task_id, "test-task");
  assert.equal(JSON.parse(result.content[0].text.split("\n\n")[1]).task_id, "test-task");
  assert.deepEqual(requests.map(({ path }) => path), [
    "/mcp/status", "/mcp/tools", "/mcp/tool/task_submit", "/mcp/tool/task_status", "/mcp/tool/task_result",
  ]);
  assert.deepEqual(requests[2].args.params, { name: "Fixture" });
  assert.equal(requests[3].args.task_id, "test-task");
});

const fixtureCatalog = [
  {
    name: "asset_audit",
    description: "Audit asset dependencies and redirectors.\nInspect typed package edges.",
    parameters: [
      { name: "folder", type: "string", required: true },
      { name: "limit", type: "integer", default: "20" },
      { name: "recursive", type: "boolean", default: "true" },
      { name: "unusable_default", type: "number", default: "invalid" },
    ],
    annotations: { readOnlyHint: true },
  },
  {
    name: "widget_editor",
    description: "Inspect and edit UMG widget layout, render transform, and properties.",
    annotations: { readOnlyHint: false },
  },
  {
    name: "task_submit",
    description: "Queue a tool for execution",
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  },
];

async function catalogFixture(t) {
  const calls = [];
  const url = await serve(t, async (request, response) => {
    const body = [];
    for await (const chunk of request) body.push(chunk);
    calls.push({ url: request.url, args: body.length ? JSON.parse(Buffer.concat(body)) : undefined });
    if (request.url === "/mcp/tools") return json(response, { tools: fixtureCatalog });
    if (request.url === "/mcp/status") return json(response, { status: "running", projectName: "Fixture", projectDirectory: "/tmp/Fixture", processId: 4321, engineVersion: "5.7.4" });
    if (request.url === "/mcp/tool/asset_audit") {
      return json(response, { success: true, message: "Audit complete", data: { redirectors: [] } });
    }
    return json(response, { success: false, message: "unexpected endpoint" }, 404);
  });
  return { url, calls };
}

test("full mode corrects the read-only hint on a legacy task dispatcher", { timeout: 8000 }, async (t) => {
  const { url } = await catalogFixture(t);
  const client = await connectBridge(t, url);
  const tools = (await client.listTools()).tools;
  assert.deepEqual(tools.find(({ name }) => name === "unreal_task_submit").annotations, {
    readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true,
  });
  assert.ok(!tools.some(({ name }) => name === "unreal_recover_task"));
});

test("the bound bridge recovers only its acknowledged task on the original editor", { timeout: 8000 }, async (t) => {
  const [expectedFile, otherFile] = await projectFixture(t);
  let editorPid = 4321;
  let projectFile = expectedFile;
  let resultState = "completed";
  let resultTool = "asset_audit";
  let contradictoryResult = false;
  let statusTool = "asset_audit";
  let statusState = "running";
  let statusReads = 0;
  let loseTracking = true;
  const endpointCalls = [];
  const taskId = "a73b074dc3404426a81f72159a33c3c1";
  const url = await serve(t, async (request, response) => {
    if (request.url === "/mcp/status") {
      return json(response, { status: "running", projectFile, processId: editorPid, capabilities: { editorPidBinding: true } });
    }
    if (request.url === "/mcp/tools") return json(response, { tools: fixtureCatalog });

    const body = [];
    for await (const chunk of request) body.push(chunk);
    const args = JSON.parse(Buffer.concat(body).toString());
    endpointCalls.push({ path: request.url, args, pid: request.headers["x-ue-editor-pid"] });
    switch (request.url) {
      case "/mcp/tool/task_submit":
        return json(response, { success: true, data: { task_id: taskId, tool_name: "asset_audit" } });
      case "/mcp/tool/task_status":
        if (loseTracking && statusReads === 2) return json(response, { success: false, message: "tracking interrupted" }, 400);
        return json(response, { success: true, data: {
          task_id: taskId, tool_name: statusTool, status: statusState, progress: statusReads++ * 35,
        } });
      case "/mcp/tool/task_result": {
        const success = resultState === "completed" || contradictoryResult;
        return json(response, {
          success, message: success ? "Audit complete" : "Compile failed",
          data: { task_id: taskId, tool_name: resultTool, status: resultState, success, data: { redirectors: [] } },
        }, success ? 200 : 400);
      }
      default:
        return json(response, { success: false }, 404);
    }
  });
  const config = { MCP_EXPECTED_PROJECT_FILE: expectedFile, MCP_ALLOWED_TOOLS: "asset_audit" };
  const client = await connectBridge(t, url, { ...config, MCP_TOOL_MODE: "discovery" });
  assert.ok((await client.listTools()).tools.some(({ name }) => name === "unreal_recover_task"));
  const recover = (task_id = taskId) => client.callTool({ name: "unreal_recover_task", arguments: { task_id } });
  assert.equal((await recover("missing")).isError, true);
  assert.equal((await recover("bad/id")).isError, true);
  assert.deepEqual(endpointCalls, []);

  const progress = [];
  const failedCall = await client.callTool({
    name: "unreal_tool_call",
    arguments: { name: "asset_audit", arguments: { folder: "/Game" } },
  }, undefined, { onprogress: (event) => progress.push(event) });
  assert.equal(failedCall.isError, true);
  assert.deepEqual(failedCall.structuredContent.task, { task_id: taskId, tool_name: "asset_audit" });
  assert.deepEqual(progress.map(({ progress: value }) => value), [0, 35]);
  assert.match(progress[0].message, new RegExp(taskId));
  assert.ok(endpointCalls.every(({ pid }) => pid === "4321"));
  assert.equal(endpointCalls.length, 4);

  const other = await connectBridge(t, url, config);
  assert.ok((await other.listTools()).tools.some(({ name }) => name === "unreal_recover_task"));
  assert.equal((await other.callTool({ name: "unreal_recover_task", arguments: { task_id: taskId } })).isError, true);
  editorPid = 9999;
  assert.match((await recover()).structuredContent.message, /process changed/);
  editorPid = 4321;
  projectFile = otherFile;
  assert.match((await recover()).structuredContent.message, /different project/);
  projectFile = expectedFile;
  assert.equal(endpointCalls.length, 4);

  loseTracking = false;
  const pending = await recover();
  assert.equal(pending.isError, false);
  assert.equal(pending.structuredContent.task.status, "running");
  statusTool = "widget_editor";
  assert.match((await recover()).structuredContent.message, /different task or tool/);
  assert.ok(!endpointCalls.some(({ path }) => path.endsWith("task_result")));
  statusTool = "asset_audit";
  statusState = "completed";
  resultTool = "widget_editor";
  assert.match((await recover()).structuredContent.message, /matching task result/);
  resultTool = "asset_audit";
  const recovered = await recover();
  assert.equal(recovered.isError, false);
  assert.deepEqual(recovered.structuredContent.data, { redirectors: [] });
  assert.equal(recovered.structuredContent.task.task_id, taskId);
  statusState = resultState = "failed";
  contradictoryResult = true;
  assert.match((await recover()).structuredContent.message, /matching task result/);
  contradictoryResult = false;
  const nativeFailure = await recover();
  assert.equal(nativeFailure.isError, true);
  assert.equal(nativeFailure.structuredContent.task.status, "failed");
  assert.equal(nativeFailure.structuredContent.message, "Compile failed");
  assert.equal(endpointCalls.filter(({ path }) => path.endsWith("task_submit")).length, 1);
});

test("full mode preserves legacy fallback and text receipts when tracking fails", { timeout: 8000 }, async (t) => {
  const [expectedFile] = await projectFixture(t);
  let useLegacy = true;
  const url = await serve(t, (request, response) => {
    switch (request.url) {
      case "/mcp/status":
        return json(response, { status: "running", projectFile: expectedFile, processId: 4321, capabilities: { editorPidBinding: true } });
      case "/mcp/tools":
        return json(response, { tools: fixtureCatalog });
      case "/mcp/tool/task_submit":
        return useLegacy
          ? json(response, {}, 404)
          : json(response, { success: true, data: { task_id: "fixture-task", tool_name: "asset_audit" } });
      case "/mcp/tool/task_status":
        return json(response, { success: false, message: "tracking interrupted" }, 400);
      default:
        return json(response, { success: true, message: "Legacy audit complete" });
    }
  });
  const client = await connectBridge(t, url, { MCP_EXPECTED_PROJECT_FILE: expectedFile });
  const call = () => client.callTool({ name: "unreal_asset_audit" });
  assert.deepEqual((await call()).structuredContent, { success: true, message: "Legacy audit complete" });
  useLegacy = false;
  const failure = await call();
  const receiptText = failure.content[0].text.split("\n\n")[1];
  assert.deepEqual(JSON.parse(receiptText), { task_id: "fixture-task", tool_name: "asset_audit" });
  const expired = await client.callTool({ name: "unreal_recover_task", arguments: { task_id: "fixture-task" } });
  assert.equal(expired.isError, true);
  assert.match(expired.structuredContent.message, /may have expired/);
});

test("a receipt window evicts only the oldest entries", async () => {
  const checks = [];
  const recovery = createTaskRecovery(
    async () => ({ editorPid: 4321 }),
    async (receipt) => { checks.push(receipt.task_id); return { success: true }; },
  );
  for (let index = 0; index <= 128; index++) assert.ok(recovery.remember(`task-${index}`, "asset_audit", 4321));
  assert.match((await recovery.recover("task-0")).message, /evicted/);
  assert.deepEqual(checks, []);
  assert.equal((await recovery.recover("task-1")).success, true);
  assert.deepEqual(checks, ["task-1"]);
});

test("project-bound polling rejects mismatched task evidence", { timeout: 4000 }, async (t) => {
  for (const phase of ["submission", "status", "result", "terminal verdict", "HTTP failure"]) {
    await t.test(phase, async (t) => {
      const own = { task_id: "our-task", tool_name: "asset_audit" };
      const foreign = { task_id: "foreign-task", tool_name: "blueprint_query" };
      const endpoints = [];
      const url = await serve(t, (request, response) => {
        endpoints.push(request.url);
        if (request.url.endsWith("task_submit")) {
          const data = phase === "submission" ? { ...own, tool_name: foreign.tool_name } : own;
          return json(response, { success: true, data });
        }
        const status = phase === "terminal verdict" ? "failed" : "completed";
        if (request.url.endsWith("task_status")) {
          const identity = phase === "status" ? foreign : own;
          return json(response, { success: true, data: { ...identity, status } });
        }
        const identity = phase === "result" ? foreign : own;
        return json(response, {
          success: true, data: { ...identity, status, success: true, data: { private_result: true } },
        }, phase === "HTTP failure" ? 500 : 200);
      });
      const result = await executeUnrealToolAsync(url, 1000, own.tool_name, {}, {
        editorPid: 4321, asyncTimeoutMs: 1500, pollIntervalMs: 1,
      });
      assert.equal(result.success, false);
      assert.equal(result.data, undefined);
      assert.equal(endpoints.filter((path) => path.endsWith("task_submit")).length, 1);
      if (phase === "submission") {
        assert.deepEqual(endpoints, ["/mcp/tool/task_submit"]);
        assert.equal(result.task, undefined);
      } else {
        assert.deepEqual(result.task, own);
        if (phase === "status") assert.ok(!endpoints.some((path) => path.endsWith("task_result")));
      }
    });
  }
});

test("a bridge deadline preserves an acknowledged task without claiming a native timeout", { timeout: 4000 }, async (t) => {
  const endpoints = [];
  const url = await serve(t, (request, response) => {
    endpoints.push(request.url);
    json(response, { success: true, data: { task_id: "accepted-task" } });
  });
  const result = await executeUnrealToolAsync(url, 1500, "asset_audit", {}, {
    pollIntervalMs: 1200,
    asyncTimeoutMs: 800,
  });
  assert.deepEqual(endpoints, ["/mcp/tool/task_submit"]);
  assert.equal(result.success, false);
  assert.match(result.message, /editor task outcome is unknown/);
  assert.deepEqual(result.task, { task_id: "accepted-task", tool_name: "asset_audit" });
});

test("discovery loads a small offline surface and routes searches, schemas, and calls", { timeout: 8000 }, async (t) => {
  const { url, calls } = await catalogFixture(t);
  const client = await connectBridge(t, url, { MCP_TOOL_MODE: "discovery", MCP_ASYNC_ENABLED: "false" });
  const listing = await client.listTools();
  assert.deepEqual(listing.tools.map((tool) => tool.name), [
    "unreal_status", "unreal_tool_search", "unreal_tool_schema", "unreal_tool_call", "unreal_get_ue_context",
  ]);
  assert.deepEqual(calls, []);

  const access = (name, args) => client.callTool({ name: `unreal_tool_${name}`, arguments: args });
  const widget = await access("search", { query: "UMG render transform", limit: 1 });
  assert.equal(widget.structuredContent.matches[0].name, "widget_editor");
  const readOnly = await access("search", { query: "UMG render transform", read_only: true });
  assert.deepEqual(readOnly.structuredContent.matches, []);
  const match = await access("search", { query: "unreal_asset_audit" });
  assert.equal(match.structuredContent.matches[0].name, "asset_audit");
  assert.equal((await access("search", { query: "audit", limit: 13 })).isError, true);

  const schema = (await access("schema", { name: "asset_audit" })).structuredContent.tool.inputSchema;
  assert.deepEqual(schema.required, ["folder"]);
  assert.equal(schema.properties.limit.default, 20);
  assert.equal(schema.properties.recursive.default, true);
  assert.equal(Object.hasOwn(schema.properties.unusable_default, "default"), false);
  assert.equal((await access("schema", { name: "task_submit" })).isError, true);
  assert.equal((await access("call", { name: "asset_audit", arguments: [] })).isError, true);
  await assert.rejects(client.callTool({ name: "unreal_asset_audit" }), { code: -32602 });
  assert.equal((await access("call", { name: "unlisted_tool" })).isError, true);
  assert.ok(calls.every(({ url: path }) => path === "/mcp/tools"));

  const result = await access("call", { name: "asset_audit", arguments: { folder: "/Game" } });
  assert.deepEqual(result.structuredContent.data, { redirectors: [] });
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);
  assert.deepEqual(calls.at(-1), { url: "/mcp/tool/asset_audit", args: { folder: "/Game" } });
});

test("a configured allowlist filters both direct and discovery calls", { timeout: 8000 }, async (t) => {
  const { url, calls } = await catalogFixture(t);
  const config = { MCP_ALLOWED_TOOLS: "asset_audit", MCP_ASYNC_ENABLED: "false" };
  const full = await connectBridge(t, url, config);
  const fullTools = (await full.listTools()).tools.map((tool) => tool.name);
  assert.ok(fullTools.includes("unreal_asset_audit"));
  assert.ok(!fullTools.includes("unreal_widget_editor"));
  assert.ok(!fullTools.includes("unreal_task_submit"));
  await assert.rejects(full.callTool({ name: "unreal_widget_editor" }), { code: -32602 });
  await assert.rejects(full.callTool({ name: "unreal_task_submit" }), { code: -32602 });
  assert.equal((await full.callTool({ name: "unreal_asset_audit", arguments: { folder: "/Game" } })).isError, false);
  const status = await full.callTool({ name: "unreal_status" });
  assert.equal(status.structuredContent.project_directory, "/tmp/Fixture");
  assert.equal(status.structuredContent.process_id, 4321);

  const discovery = await connectBridge(t, url, { ...config, MCP_TOOL_MODE: "discovery" });
  const denied = await discovery.callTool({ name: "unreal_tool_call", arguments: { name: "widget_editor" } });
  assert.equal(denied.isError, true);
  const result = await discovery.callTool({ name: "unreal_tool_search", arguments: { query: "widget editor" } });
  assert.deepEqual(result.structuredContent.matches, []);
  assert.deepEqual(calls.filter(({ url: path }) => path.startsWith("/mcp/tool/")).map(({ url: path }) => path), ["/mcp/tool/asset_audit"]);
});

test("an unavailable editor catalog is distinct from a successful empty search", { timeout: 8000 }, async (t) => {
  const url = await serve(t, (request, response) => json(response, request.url === "/mcp/status" ? { status: "running", projectName: "Fixture" } : {}));
  const client = await connectBridge(t, url, { MCP_TOOL_MODE: "discovery" });
  const search = await client.callTool({ name: "unreal_tool_search", arguments: { query: "asset" } });
  assert.equal(search.isError, true);
  assert.match(search.content[0].text, /catalog/);
  const status = await client.callTool({ name: "unreal_status" });
  assert.equal(status.isError, true);
  assert.equal(status.structuredContent.connected, true);
  assert.equal(status.structuredContent.total_tools, null);
});

test("project binding refuses a different .uproject in the same directory", { timeout: 8000 }, async (t) => {
  const [expectedFile, otherFile] = await projectFixture(t);
  const received = [];
  let projectFile = otherFile;
  let allowBinding = true;
  const url = await serve(t, (request, response) => {
    received.push(request.url);
    if (request.url === "/mcp/status") {
      return json(response, { status: "running", projectFile, processId: 4321, capabilities: { editorPidBinding: allowBinding } });
    }
    if (request.url === "/mcp/tools") {
      assert.equal(request.headers["x-ue-editor-pid"], "4321");
      return json(response, { tools: fixtureCatalog });
    }
    return json(response, {}, 404);
  });
  const client = await connectBridge(t, url, {
    MCP_TOOL_MODE: "discovery", MCP_EXPECTED_PROJECT_FILE: expectedFile,
  });

  const status = await client.callTool({ name: "unreal_status" });
  assert.equal(status.isError, true);
  assert.equal(status.structuredContent.project_verified, false);
  assert.equal(status.structuredContent.project_file, otherFile);
  assert.match(status.structuredContent.message, /different project/);
  const denied = await client.callTool({
    name: "unreal_tool_call", arguments: { name: "asset_audit", arguments: { folder_path: "/Game" } },
  });
  assert.equal(denied.isError, true);
  assert.deepEqual(received, ["/mcp/status", "/mcp/status"]);

  projectFile = expectedFile;
  allowBinding = false;
  const olderPlugin = await client.callTool({ name: "unreal_status" });
  assert.equal(olderPlugin.structuredContent.project_verified, false);
  assert.match(olderPlugin.structuredContent.message, /does not support project binding/);
  assert.equal(received.at(-1), "/mcp/status");
  allowBinding = true;
  const verified = await client.callTool({ name: "unreal_status" });
  assert.equal(verified.structuredContent.project_verified, true);
  assert.equal(verified.structuredContent.project_file, expectedFile);
  assert.equal(received.at(-1), "/mcp/tools");
});

test("a verified PID covers queue phases and process changes stop without replay", { timeout: 8000 }, async (t) => {
  const [projectFile] = await projectFixture(t);
  const received = [];
  let processId = 4321;
  let switchAfterSubmit = false;
  const task = { task_id: "verified-task", tool_name: "asset_audit" };
  const url = await serve(t, (request, response) => {
    const pid = request.headers["x-ue-editor-pid"];
    received.push([request.url, pid]);
    if (request.url === "/mcp/status") {
      return json(response, { status: "running", projectFile, processId, capabilities: { editorPidBinding: true } });
    }
    if (pid !== String(processId)) return json(response, { success: false, error: "Wrong editor" }, 409);
    if (request.url === "/mcp/tools") return json(response, { tools: fixtureCatalog });
    if (request.url === "/mcp/tool/task_submit") {
      if (switchAfterSubmit) processId = 4322;
      return json(response, { success: true, data: task });
    }
    if (request.url === "/mcp/tool/task_status") {
      return json(response, { success: true, data: { ...task, status: "completed" } });
    }
    if (request.url === "/mcp/tool/task_result") {
      return json(response, { success: true, data: { ...task, status: "completed", success: true, data: { packages: [] } } });
    }
    return json(response, {}, 404);
  });
  const client = await connectBridge(t, url, {
    MCP_TOOL_MODE: "discovery", MCP_EXPECTED_PROJECT_FILE: projectFile,
  });
  const audit = () => client.callTool({ name: "unreal_tool_call", arguments: { name: "asset_audit" } });
  assert.equal((await audit()).isError, false);
  assert.deepEqual(received, [
    ["/mcp/status", undefined], ["/mcp/tools", "4321"], ["/mcp/tool/task_submit", "4321"],
    ["/mcp/tool/task_status", "4321"], ["/mcp/tool/task_result", "4321"],
  ]);

  received.length = 0;
  switchAfterSubmit = true;
  const changed = await audit();
  assert.equal(changed.isError, true);
  assert.match(changed.structuredContent.message, /process changed/);
  assert.deepEqual(received, [
    ["/mcp/status", undefined], ["/mcp/tools", "4321"], ["/mcp/tool/task_submit", "4321"],
    ["/mcp/tool/task_status", "4321"],
  ]);
});

test("project binding distinguishes separate files from case aliases", async (t) => {
  const [projectFile] = await projectFixture(t);
  const reportedProject = projectFile.replace("Selected Project.uproject", "selected project.uproject");
  let separateFile = true;
  try {
    await writeFile(reportedProject, "{}", { flag: "wx" });
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
    separateFile = false;
  }

  const expected = await loadExpectedProject(projectFile, "http://127.0.0.1:3000");
  const status = { connected: true, projectFile: reportedProject, processId: 4321, capabilities: { editorPidBinding: true } };
  const target = await verifyEditorTarget(status, expected);
  if (separateFile || process.platform !== "win32") assert.match(target.error, /different project/);
  else assert.equal(target.editorPid, 4321);
});

test("a restarted editor invalidates the full-mode catalog and pins direct calls", { timeout: 8000 }, async (t) => {
  const [projectFile] = await projectFixture(t);
  let processId = 4321;
  const calls = [];
  const url = await serve(t, (request, response) => {
    if (request.url === "/mcp/status") {
      return json(response, { status: "running", projectFile, processId, capabilities: { editorPidBinding: true } });
    }
    const pid = request.headers["x-ue-editor-pid"];
    assert.equal(pid, String(processId));
    calls.push([request.url, pid]);
    if (request.url === "/mcp/tools") {
      return json(response, { tools: fixtureCatalog.filter(({ name }) => name === (processId === 4321 ? "asset_audit" : "widget_editor")) });
    }
    return json(response, { success: true, data: { project: projectFile } });
  });
  const client = await connectBridge(t, url, {
    MCP_EXPECTED_PROJECT_FILE: projectFile, MCP_ASYNC_ENABLED: "false",
  });
  const original = await client.listTools();
  assert.ok(original.tools.some(({ name }) => name === "unreal_asset_audit"));
  processId = 4322;
  await assert.rejects(client.callTool({ name: "unreal_asset_audit" }), { code: -32602 });
  assert.equal((await client.callTool({ name: "unreal_widget_editor" })).isError, false);
  assert.deepEqual(calls, [
    ["/mcp/tools", "4321"], ["/mcp/tools", "4322"], ["/mcp/tool/widget_editor", "4322"],
  ]);
});

test("serialized calls wait for completion and skip canceled queued work", { timeout: 8000 }, async (t) => {
  const started = deferred();
  const released = deferred();
  const calls = [];
  t.after(() => released.resolve());
  const url = await serve(t, async (request, response) => {
    if (request.url === "/mcp/status") return json(response, { status: "running" });
    if (request.url === "/mcp/tools") return json(response, { tools: fixtureCatalog });
    const body = [];
    for await (const chunk of request) body.push(chunk);
    const { label } = JSON.parse(Buffer.concat(body));
    calls.push(label);
    if (label === "first") {
      started.resolve();
      await released.promise;
    }
    return json(response, { success: true, message: label });
  });
  const client = await connectBridge(t, url, { MCP_SERIALIZE_CALLS: "true", MCP_ASYNC_ENABLED: "false" });
  await client.listTools();
  const call = (label, signal) => client.callTool(
    { name: "unreal_asset_audit", arguments: { label } }, undefined, { signal },
  );
  const first = call("first");
  await started.promise;
  const controller = new AbortController();
  const cancelled = assert.rejects(call("cancelled", controller.signal));
  const last = call("last");
  await client.ping();
  assert.deepEqual(calls, ["first"]);
  controller.abort();
  await cancelled;
  await client.ping();
  released.resolve();
  const results = await Promise.all([first, last]);
  assert.deepEqual(results.map(({ structuredContent }) => structuredContent.message), ["first", "last"]);
  assert.deepEqual(calls, ["first", "last"]);
});

test("cancelling queued calls makes capacity available while the active call runs", async (t) => {
  const enqueue = createCallQueue(true);
  const released = deferred();
  t.after(() => released.resolve());
  const first = enqueue(() => released.promise);
  const controllers = Array.from({ length: 31 }, () => new AbortController());
  const pending = controllers.map(({ signal }) => assert.rejects(enqueue(() => {
    assert.fail("cancelled work must never start");
  }, signal), { name: "AbortError" }));
  assert.equal(enqueue(() => assert.fail("the queue is full")), null);

  for (const controller of controllers) controller.abort();
  let replacementStarted = false;
  const replacement = enqueue(() => { replacementStarted = true; });
  assert.ok(replacement, "cancelled calls immediately free waiting slots");
  await Promise.all(pending);
  assert.equal(replacementStarted, false);
  released.resolve();
  await Promise.all([first, replacement]);
  assert.equal(replacementStarted, true);
});

test("an incomplete submission response times out without replaying the mutation", { timeout: 4000 }, async (t) => {
  const requests = [];
  const unrealMcpUrl = await serve(t, (request, response) => {
    requests.push(request.url);
    response.writeHead(200, { "Content-Type": "application/json" });
    response.write('{"success":');
  });

  const result = await executeUnrealToolAsync(unrealMcpUrl, 300, "save_asset", {});
  assert.equal(result.success, false);
  assert.match(result.message, /outcome is unknown/);
  assert.equal(result.task, undefined);
  assert.deepEqual(requests, ["/mcp/tool/task_submit"]);
});

test("a legacy editor without task_submit retains synchronous compatibility", { timeout: 4000 }, async (t) => {
  const unrealMcpUrl = await serve(t, (request, response) => {
    if (request.url === "/mcp/tool/task_submit") {
      return json(response, { success: false, message: "Tool 'task_submit' not found" }, 400);
    }
    assert.equal(request.url, "/mcp/tool/asset_search");
    return json(response, { success: true, message: "Assets found" });
  });

  const result = await executeUnrealToolAsync(unrealMcpUrl, 1000, "asset_search", {});
  assert.equal(result.success, true);
});

test("the overall deadline also limits submission with a longer HTTP timeout", { timeout: 3000 }, async (t) => {
  const requests = [];
  const unrealMcpUrl = await serve(t, (request, response) => {
    requests.push(request.url);
    response.writeHead(200, { "Content-Type": "application/json" });
    response.write('{"success":');
  });

  const result = await executeUnrealToolAsync(unrealMcpUrl, 5000, "asset_search", {}, {
    asyncTimeoutMs: 500,
  });
  assert.equal(result.success, false);
  assert.match(result.message, /submission outcome is unknown/);
  assert.deepEqual(requests, ["/mcp/tool/task_submit"]);
});

test("the overall deadline also limits retrieval of a completed task", { timeout: 3500 }, async (t) => {
  const requests = [];
  const unrealMcpUrl = await serve(t, (request, response) => {
    requests.push(request.url);
    switch (request.url) {
      case "/mcp/tool/task_submit":
        return json(response, { success: true, data: { task_id: "test-task" } });
      case "/mcp/tool/task_status":
        return json(response, { success: true, data: { status: "completed" } });
      case "/mcp/tool/task_result":
        response.writeHead(200, { "Content-Type": "application/json" });
        return response.write('{"success":');
      default:
        return json(response, { success: false }, 404);
    }
  });

  const result = await executeUnrealToolAsync(unrealMcpUrl, 5000, "asset_search", {}, {
    asyncTimeoutMs: 1000,
    pollIntervalMs: 1,
  });
  assert.equal(result.success, false);
  assert.match(result.message, /completed but failed to retrieve result/);
  assert.deepEqual(result.task, { task_id: "test-task", tool_name: "asset_search" });
  assert.deepEqual(requests, ["/mcp/tool/task_submit", "/mcp/tool/task_status", "/mcp/tool/task_result"]);
});

test("the deadline settles even when a transport does not reject its body read on abort", { timeout: 3500 }, async (t) => {
  let resultSignal;
  t.mock.method(globalThis, "fetch", async (url, { signal }) => {
    if (url.endsWith("task_result")) {
      resultSignal = signal;
      return { ok: true, status: 200, json: () => new Promise(() => {}) };
    }
    const data = url.endsWith("task_submit") ? { task_id: "test-task" } : { status: "completed" };
    return { ok: true, status: 200, json: async () => ({ success: true, data }) };
  });
  const result = await executeUnrealToolAsync("http://127.0.0.1:1", 5000, "asset_search", {}, {
    asyncTimeoutMs: 150,
    pollIntervalMs: 1,
  });
  assert.equal(result.success, false);
  assert.match(result.message, /completed but failed to retrieve result/);
  assert.equal(result.task.task_id, "test-task");
  assert.equal(resultSignal.aborted, true);
});

test("a known PID rejection stops polling even if body cleanup stalls", { timeout: 3500 }, async (t) => {
  const endpoints = [];
  const task = { task_id: "test-task", tool_name: "asset_search" };
  let rejectionSignal;
  t.mock.method(globalThis, "fetch", async (url, { signal }) => {
    endpoints.push(new URL(url).pathname);
    if (url.endsWith("task_submit")) {
      return { ok: true, status: 200, json: async () => ({ success: true, data: task }) };
    }
    rejectionSignal = signal;
    return { ok: false, status: 409, body: { cancel: () => new Promise(() => {}) } };
  });
  const result = await executeUnrealToolAsync("http://127.0.0.1:1", 100, task.tool_name, {}, {
    editorPid: 4321,
    asyncTimeoutMs: 400,
    pollIntervalMs: 1,
  });
  assert.equal(result.success, false);
  assert.match(result.message, /process changed/);
  assert.deepEqual(result.task, task);
  assert.equal(rejectionSignal.aborted, true);
  assert.deepEqual(endpoints, ["/mcp/tool/task_submit", "/mcp/tool/task_status"]);
});

test("native timed_out is terminal and only increasing progress is emitted", { timeout: 3000 }, async (t) => {
  let statusCount = 0;
  let resultCount = 0;
  const progress = [];
  const unrealMcpUrl = await serve(t, (request, response) => {
    switch (request.url) {
      case "/mcp/tool/task_submit":
        return json(response, { success: true, data: { task_id: "test-task" } });
      case "/mcp/tool/task_status": {
        const reportedProgress = [-1, 0, 0, 40, 20][statusCount++] ?? 40;
        return json(response, {
          success: true,
          data: { status: statusCount < 6 ? "running" : "timed_out", progress: reportedProgress },
        });
      }
      case "/mcp/tool/task_result":
        resultCount++;
        return json(response, { success: false, message: "Editor task timed out after 1000 ms" }, 400);
      default:
        return json(response, { success: false }, 404);
    }
  });

  const result = await executeUnrealToolAsync(unrealMcpUrl, 1000, "asset_search", {}, {
    asyncTimeoutMs: 1800,
    pollIntervalMs: 1,
    onProgress: ({ progress: value, total }) => progress.push({ value, total }),
  });
  assert.deepEqual(result, {
    success: false,
    message: "Editor task timed out after 1000 ms",
    task: { task_id: "test-task", tool_name: "asset_search" },
  });
  assert.deepEqual(progress, [{ value: 0, total: 100 }, { value: 40, total: 100 }]);
  assert.equal(statusCount, 6);
  assert.equal(resultCount, 1);
});

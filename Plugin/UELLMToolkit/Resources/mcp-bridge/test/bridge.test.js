import assert from "node:assert/strict";
import { createServer } from "node:http";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { executeUnrealToolAsync } from "../lib.js";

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

test("stdio bridge lists and calls a tool through the editor queue", { timeout: 8000 }, async (t) => {
  const requests = [];
  const unrealMcpUrl = await serve(t, async (request, response) => {
    const body = [];
    for await (const chunk of request) body.push(chunk);
    const args = body.length ? JSON.parse(Buffer.concat(body).toString()) : undefined;
    requests.push({ path: request.url, args });
    switch (request.url) {
      case "/mcp/status":
        return json(response, { projectName: "Fixture", engineVersion: "5.7.4" });
      case "/mcp/tools":
        return json(response, { tools: [{ name: "asset_search", description: "Find assets", parameters: [] }] });
      case "/mcp/tool/task_submit":
        return json(response, { success: true, data: { task_id: "test-task" } });
      case "/mcp/tool/task_status":
        return json(response, { success: true, data: { status: "completed" } });
      case "/mcp/tool/task_result":
        return json(response, { success: true, message: "Assets found", data: { assets: ["/Game/Fixture"] } });
      default:
        return json(response, { success: false }, 404);
    }
  });

  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("../index.js", import.meta.url))],
    env: { UNREAL_MCP_URL: unrealMcpUrl, MCP_ASYNC_ENABLED: "true", MCP_POLL_INTERVAL_MS: "1" },
    stderr: "pipe",
  });
  const client = new Client({ name: "bridge-test", version: "1.0.0" });
  t.after(() => client.close());
  await client.connect(transport);
  const tools = await client.listTools();
  assert.ok(tools.tools.some((tool) => tool.name === "unreal_asset_search"));
  const result = await client.callTool({ name: "unreal_asset_search", arguments: { name: "Fixture" } });
  assert.equal(result.isError, false);
  assert.match(result.content[0].text, /\/Game\/Fixture/);
  assert.deepEqual(requests.map(({ path }) => path), [
    "/mcp/status", "/mcp/tools", "/mcp/tool/task_submit", "/mcp/tool/task_status", "/mcp/tool/task_result",
  ]);
  assert.deepEqual(requests[2].args.params, { name: "Fixture" });
  assert.equal(requests[3].args.task_id, "test-task");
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

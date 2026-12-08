import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { searchCatalog } from "../tool-catalog.js";

const editor = new URL(process.env.UNREAL_MCP_URL || "http://127.0.0.1:3000");
const bridge = fileURLToPath(new URL("../index.js", import.meta.url));
const queries = [
  ["broken hard dependencies and redirectors", "asset_audit"],
  ["compile Blueprint compiler errors", "blueprint_diagnostics"],
  ["UMG render transform pivot", "widget_editor"],
  ["find assets by name and class filter", "asset_search"],
  ["run PIE input sequence capture", "gameplay_debug"],
  ["frame rate memory profile during PIE", "runtime_profiler"],
  ["read output log", "get_output_log"],
  ["reverse references assets depend on package", "asset_referencers"],
  ["inspect Blueprint recursive class defaults", "blueprint_query"],
  ["retarget skeletal rig chain", "retarget"],
  ["rank scene bottleneck actors triangles and draw calls", "unreal_scene_performance"],
  ["get level actors", "get_level_actors"],
];

async function fetchJson(path) {
  const response = await fetch(new URL(path, editor), { redirect: "error", signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error(`Editor returned HTTP ${response.status} for ${path}`);
  return response.json();
}

async function list(mode) {
  const client = new Client({ name: "toolkit-catalog-benchmark", version: "1.0.0" });
  try {
    await client.connect(new StdioClientTransport({
      command: process.execPath,
      args: [bridge],
      env: { UNREAL_MCP_URL: editor.origin, MCP_TOOL_MODE: mode, MCP_REQUEST_TIMEOUT_MS: "5000" },
      stderr: "pipe",
    }));
    const response = await client.listTools();
    return { tools: response.tools.length, json_bytes: Buffer.byteLength(JSON.stringify(response)) };
  } finally {
    await client.close();
  }
}

if (editor.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(editor.hostname)
  || editor.username || editor.password) {
  throw new Error("Use a local toolkit HTTP endpoint in UNREAL_MCP_URL.");
}

const status = await fetchJson("/mcp/status");
const catalog = (await fetchJson("/mcp/tools")).tools;
if (status.status !== "running" || !Array.isArray(catalog)) throw new Error("Expected the live Unreal toolkit catalog.");

const namesOnly = catalog.map(({ name }) => ({ name }));
const outcomes = queries.map(([query, expected]) => {
  const rank = (tools) => searchCatalog(tools, query, { limit: 3 })
    .findIndex(({ name }) => name === expected) + 1 || null;
  return { query, expected, name_only_rank: rank(namesOnly), weighted_rank: rank(catalog) };
});

console.log(JSON.stringify({
  engine: status.engineVersion,
  toolkit: status.version,
  full: await list("full"),
  discovery: await list("discovery"),
  outcomes,
}, null, 2));

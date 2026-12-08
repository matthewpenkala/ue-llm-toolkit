#!/usr/bin/env node

/**
 * UE5 MCP Server
 *
 * Bridges MCP-compatible AI clients to Unreal Engine 5's editor via HTTP REST API.
 * The UnrealClaude plugin runs an HTTP server (default port 3000) with editor manipulation tools.
 *
 * Environment Variables:
 *   UNREAL_MCP_URL - Base URL for Unreal MCP server (default: http://127.0.0.1:3000)
 *   MCP_REQUEST_TIMEOUT_MS - HTTP request timeout in milliseconds (default: 30000)
 *   INJECT_CONTEXT - Enable automatic context injection on tool calls (default: false)
 *   MCP_TOOL_MODE - "full" or "discovery" (default: full)
 *   MCP_ALLOWED_TOOLS - Optional comma-separated editor tool names
 *   MCP_EXPECTED_PROJECT_FILE - Optional absolute .uproject to bind editor requests to
 *   MCP_SERIALIZE_CALLS - Process one editor tool call at a time through this bridge
 */

import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ErrorCode,
  ListToolsRequestSchema,
  McpError,
} from "@modelcontextprotocol/sdk/types.js";

// Dynamic context loader for UE 5.7 API documentation
import {
  getContextForTool,
  getContextForQuery,
  listCategories,
  getCategoryInfo,
  loadContextForCategory,
} from "./context-loader.js";

// Extracted library functions
import {
  log,
  fetchUnrealTools as _fetchUnrealTools,
  executeUnrealTool as _executeUnrealTool,
  executeUnrealToolAsync as _executeUnrealToolAsync,
  checkUnrealConnection as _checkUnrealConnection,
  recoverUnrealTask,
} from "./lib.js";
import { describeTool, discoveryTools, isExposedTool, parseAllowedTools, searchCatalog } from "./tool-catalog.js";
import { createCallQueue, loadExpectedProject, verifyEditorTarget } from "./editor-target.js";
import { createTaskRecovery, recoveryTool } from "./task-recovery.js";

const BRIDGE_VERSION = "1.5.0";

// Configuration with defaults
const CONFIG = {
  unrealMcpUrl: (process.env.UNREAL_MCP_URL || "http://127.0.0.1:3000").replace(/\/+$/, ""),
  requestTimeoutMs: parseInt(process.env.MCP_REQUEST_TIMEOUT_MS, 10) || 30000,
  injectContext: process.env.INJECT_CONTEXT === "true",
  asyncEnabled: process.env.MCP_ASYNC_ENABLED !== "false",
  asyncTimeoutMs: parseInt(process.env.MCP_ASYNC_TIMEOUT_MS, 10) || 300000,
  pollIntervalMs: parseInt(process.env.MCP_POLL_INTERVAL_MS, 10) || 2000,
  toolMode: process.env.MCP_TOOL_MODE ?? "full",
  allowedTools: parseAllowedTools(process.env.MCP_ALLOWED_TOOLS),
  serializeCalls: process.env.MCP_SERIALIZE_CALLS === "true",
};

if (CONFIG.toolMode !== "full" && CONFIG.toolMode !== "discovery") {
  throw new Error("MCP_TOOL_MODE must be full or discovery");
}
const useDiscovery = CONFIG.toolMode === "discovery";
const queueEditorCall = createCallQueue(CONFIG.serializeCalls);
let expectedProject = null;
let fullCatalog = { names: new Set(), editorPid: undefined };

// Bind CONFIG values to library functions for convenience
const checkUnrealConnection = () => _checkUnrealConnection(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs);

async function acquireTarget() {
  if (!expectedProject) return {};
  return verifyEditorTarget(await checkUnrealConnection(), expectedProject);
}

const taskRecovery = createTaskRecovery(
  acquireTarget,
  (receipt, editorPid) => recoverUnrealTask(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs, receipt, editorPid),
);

async function readCatalog(editorPid) {
  try {
    const tools = await _fetchUnrealTools(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs, editorPid);
    if (tools) {
      return {
        tools: tools.filter((tool) => isExposedTool(tool?.name, CONFIG.allowedTools, useDiscovery)
          && !(expectedProject && `unreal_${tool.name}` === recoveryTool.name)),
      };
    }
    return { error: "Could not read the editor tool catalog. Check unreal_status." };
  } catch (error) {
    return { error: error.message };
  }
}

function rememberCatalog(tools, editorPid) {
  fullCatalog = { names: new Set(tools?.map((tool) => tool.name)), editorPid };
}

async function runEditorCall(operation, signal) {
  return queueEditorCall(operation, signal) ?? toolError("The bridge call queue is full. Wait for the current calls to complete.");
}

const statusTool = {
  name: "unreal_status",
  description: "Check the Unreal Editor connection and the available tool catalog.",
  inputSchema: { type: "object", properties: {} },
  annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
};

const contextTool = {
  name: "unreal_get_ue_context",
  description: `Get Unreal Engine 5.7 API context/documentation. Use when you need UE5 API patterns, examples, or best practices. Categories: ${listCategories().join(", ")}. Can also search by query keywords.`,
  inputSchema: {
    type: "object",
    properties: {
      category: { type: "string", description: `Category to load: ${listCategories().join(", ")}` },
      query: { type: "string", description: "Keywords to look up, for example 'state machine transitions'." },
    },
  },
  annotations: statusTool.annotations,
};

function toolError(message) {
  return { content: [{ type: "text", text: message }], isError: true };
}

function catalogResult(data) {
  return { structuredContent: data, content: [{ type: "text", text: JSON.stringify(data) }] };
}

function unavailableTool(name) {
  return new McpError(ErrorCode.InvalidParams, `Unknown or unavailable tool: ${name}`);
}

// Create the MCP server
const server = new Server(
  {
    name: "ue5-mcp-server",
    version: BRIDGE_VERSION,
  },
  {
    capabilities: {
      tools: {},
    },
  }
);

// Handle list_tools request
server.setRequestHandler(ListToolsRequestSchema, async () => {
  const recoveryTools = expectedProject ? [recoveryTool] : [];
  if (useDiscovery) {
    return { tools: [statusTool, ...discoveryTools, contextTool, ...recoveryTools] };
  }

  const status = await checkUnrealConnection();
  const target = await verifyEditorTarget(status, expectedProject);

  if (!status.connected || target.error) {
    rememberCatalog();
    log.info("Editor catalog unavailable", { reason: target.error || status.reason });
    return {
      tools: [
        { ...statusTool, description: statusTool.description + " Check the configured editor before using its tools." },
        ...recoveryTools,
      ],
    };
  }

  const { tools: unrealTools } = await readCatalog(target.editorPid);
  rememberCatalog(unrealTools, target.editorPid);
  const mcpTools = [
    { ...statusTool, description: `${statusTool.description} Connected to ${status.projectName || "Unknown Project"} (${status.engineVersion || "Unknown"}).` },
    ...(unrealTools ?? []).map((tool) => describeTool(tool, `unreal_${tool.name}`)),
    contextTool,
    ...recoveryTools,
  ];

  log.info("Tools listed", { count: mcpTools.length, connected: true });
  return { tools: mcpTools };
});

// Handle call_tool request
server.setRequestHandler(CallToolRequestSchema, async (request, extra) => {
  const { name, arguments: args } = request.params;
  const signal = extra?.signal;
  const progressToken = request.params._meta?.progressToken;

  if (expectedProject && name === recoveryTool.name) {
    const result = await taskRecovery.recover(args?.task_id);
    return { ...catalogResult(result), isError: !result.success };
  }

  if (useDiscovery && name === "unreal_tool_search") {
    const { query, limit = 5, read_only: readOnly = false } = args ?? {};
    if (typeof query !== "string" || !query.trim() || query.length > 256
      || !Number.isInteger(limit) || limit < 1 || limit > 12 || typeof readOnly !== "boolean") {
      return toolError("Use a nonempty query of up to 256 characters, a limit from 1 to 12, and an optional read_only boolean.");
    }
    const target = await acquireTarget();
    if (target.error) return toolError(target.error);
    const { tools, error } = await readCatalog(target.editorPid);
    if (error) return toolError(error);
    return catalogResult({ matches: searchCatalog(tools, query, { limit, readOnly }) });
  }

  if (useDiscovery && (name === "unreal_tool_schema" || name === "unreal_tool_call")) {
    const { name: toolName, arguments: toolArgs = {} } = args ?? {};
    if (!isExposedTool(toolName, CONFIG.allowedTools, true)) {
      return toolError("Use an editor tool name available in unreal_tool_search.");
    }
    if (name === "unreal_tool_call" && (!toolArgs || typeof toolArgs !== "object" || Array.isArray(toolArgs))) {
      return toolError("Tool arguments must be a JSON object.");
    }
    const useTool = async () => {
      const target = await acquireTarget();
      if (target.error) return toolError(target.error);
      const { tools, error } = await readCatalog(target.editorPid);
      if (error) return toolError(error);
      const tool = tools.find((entry) => entry.name === toolName);
      if (!tool) return toolError(`Editor tool '${toolName}' is unavailable. Check unreal_status and search again.`);
      if (name === "unreal_tool_schema") return catalogResult({ tool: describeTool(tool) });
      signal?.throwIfAborted();
      return callEditorTool(toolName, toolArgs, progressToken, target.editorPid, signal);
    };
    return name === "unreal_tool_schema" ? useTool() : runEditorCall(useTool, signal);
  }

  // Handle UE context request
  if (name === "unreal_get_ue_context") {
    const { category, query } = args || {};

    let result = null;
    let matchedCategories = [];

    if (category) {
      const content = loadContextForCategory(category);
      if (content) {
        result = content;
        matchedCategories = [category];
      } else {
        return {
          content: [
            {
              type: "text",
              text: `Unknown category: ${category}. Available categories: ${listCategories().join(", ")}`,
            },
          ],
          isError: true,
        };
      }
    }
    else if (query) {
      const queryResult = getContextForQuery(query);
      if (queryResult) {
        result = queryResult.content;
        matchedCategories = queryResult.categories;
      } else {
        return {
          content: [
            {
              type: "text",
              text: `No context found for query: "${query}". Try categories: ${listCategories().join(", ")}`,
            },
          ],
          isError: false,
        };
      }
    }
    else {
      const categoryList = listCategories().map((cat) => {
        const info = getCategoryInfo(cat);
        return `- **${cat}**: Keywords: ${info.keywords.slice(0, 5).join(", ")}...`;
      });

      return {
        content: [
          {
            type: "text",
            text: `# Available UE 5.7 Context Categories\n\n${categoryList.join("\n")}\n\nUse \`category\` param for specific context or \`query\` to search by keywords.`,
          },
        ],
      };
    }

    log.info("UE context loaded", { categories: matchedCategories });

    return {
      content: [
        {
          type: "text",
          text: `# UE 5.7 Context: ${matchedCategories.join(", ")}\n\n${result}`,
        },
      ],
    };
  }

  // Handle status check
  if (name === "unreal_status") {
    const status = await checkUnrealConnection();
    const target = await verifyEditorTarget(status, expectedProject);
    const identity = {
      connected: status.connected,
      project: status.projectName,
      project_directory: status.projectDirectory,
      project_file: status.projectFile,
      expected_project_file: expectedProject?.file,
      process_id: status.processId,
      engine: status.engineVersion,
      toolkit_version: status.version,
      reason: status.reason,
      project_verified: false,
      serialize_calls: CONFIG.serializeCalls,
    };
    if (target.error || !status.connected) {
      return {
        ...catalogResult({ ...identity, message: target.error || status.reason || "Unreal Editor is disconnected." }),
        isError: true,
      };
    }
    const { tools: unrealTools, error } = await readCatalog(target.editorPid);
    const categories = {};
    const brokenTools = [];

    for (const tool of unrealTools ?? []) {
      let category = "utility";
      if (tool.name.startsWith("blueprint_")) category = "blueprint";
      else if (tool.name.startsWith("anim_blueprint")) category = "animation";
      else if (tool.name.startsWith("asset_")) category = "asset";
      else if (tool.name.startsWith("task_")) category = "task_queue";
      else if (tool.name.includes("actor") || tool.name.includes("spawn") || tool.name.includes("move") || tool.name.includes("level")) category = "actor";

      categories[category] = (categories[category] || 0) + 1;

      if (typeof tool.description !== "string" || tool.description.length < 5) {
        brokenTools.push({ name: tool.name, issue: "missing description" });
      }
    }

    const contextCategories = listCategories();
    const testContext = loadContextForCategory("animation");
    const contextStatus = testContext
      ? `OK (${contextCategories.length} categories: ${contextCategories.join(", ")})`
      : "FAILED - context files not loading";

    const response = {
      ...identity,
      project_verified: target.editorPid !== undefined && !error,
      context_system: contextStatus,
      tool_summary: categories,
      total_tools: unrealTools?.length ?? null,
      message: error || "Unreal Editor connected. The catalog lists tools available to this bridge.",
    };

    if (brokenTools.length > 0) {
      response.broken_tools = brokenTools;
      response.message = `Unreal Editor connected. ${brokenTools.length} tool(s) have issues.`;
    }

    return { ...catalogResult(response), isError: Boolean(error) };
  }

  // Strip "unreal_" prefix to get actual tool name
  const toolName = name.slice(7).toLowerCase();
  if (useDiscovery || !name.startsWith("unreal_") || !isExposedTool(toolName, CONFIG.allowedTools, false)) {
    throw unavailableTool(name);
  }
  return runEditorCall(async () => {
    const target = await acquireTarget();
    if (target.error) return toolError(target.error);
    if (fullCatalog.editorPid !== target.editorPid || !fullCatalog.names.has(toolName)) {
      const { tools, error } = await readCatalog(target.editorPid);
      if (error) return toolError(error);
      rememberCatalog(tools, target.editorPid);
      if (!fullCatalog.names.has(toolName)) throw unavailableTool(name);
    }
    signal?.throwIfAborted();
    return callEditorTool(toolName, args, progressToken, target.editorPid, signal);
  }, signal);
});

async function callEditorTool(toolName, args, progressToken, editorPid, signal) {
  // Tools excluded from auto-async: task_* tools are the async infrastructure itself
  const isTaskTool = toolName.startsWith("task_");

  let result;
  if (CONFIG.asyncEnabled && !isTaskTool) {
    const onProgress = progressToken !== undefined
      ? ({ progress, total, message }) => {
          if (signal?.aborted) return false;
          server.notification({
            method: "notifications/progress",
            params: { progressToken, progress, total, message },
          }).catch((error) => log.debug("Could not report progress", { error: error.message }));
          return true;
        }
      : undefined;

    result = await _executeUnrealToolAsync(
      CONFIG.unrealMcpUrl,
      CONFIG.requestTimeoutMs,
      toolName,
      args,
      {
        onProgress,
        onTaskSubmitted: (taskId) => {
          if (!taskRecovery.remember(taskId, toolName, editorPid) || !onProgress) return false;
          return onProgress({ progress: 0, message: `Editor acknowledged task_id ${taskId}. Use unreal_recover_task if the response is interrupted.` });
        },
        editorPid,
        pollIntervalMs: CONFIG.pollIntervalMs,
        asyncTimeoutMs: CONFIG.asyncTimeoutMs,
      }
    );
  } else {
    result = await _executeUnrealTool(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs, toolName, args, editorPid);
  }

  const success = result?.success === true;
  const message = result?.message || result?.error || (success ? "Tool completed." : "Editor returned an invalid tool result.");
  const structuredContent = {
    success,
    message,
    ...(result?.data === undefined ? {} : { data: result.data }),
    ...(result?.task === undefined ? {} : { task: result.task }),
  };
  const displayData = result?.task ? { ...result.task, ...("data" in structuredContent ? { data: result.data } : {}) } : result?.data;
  const responseText = success
    ? message + (displayData ? "\n\n" + JSON.stringify(displayData) : "")
    : `Error: ${message}` + (result?.task?.task_id ? "\n\n" + JSON.stringify(result.task) : "");
  const content = [{ type: "text", text: useDiscovery ? JSON.stringify(structuredContent) : responseText }];

  if (CONFIG.injectContext && success) {
    const context = getContextForTool(toolName);
    if (context) {
      const contextText = `## Relevant UE 5.7 API Context\n\n${context}`;
      if (useDiscovery) content.push({ type: "text", text: contextText });
      else content[0].text += `\n\n---\n\n${contextText}`;
      log.debug("Injected context for tool", { tool: toolName });
    }
  }

  return {
    content,
    structuredContent,
    isError: !success,
  };
}

// Start the server
async function main() {
  expectedProject = await loadExpectedProject(process.env.MCP_EXPECTED_PROJECT_FILE, CONFIG.unrealMcpUrl);
  const transport = new StdioServerTransport();
  await server.connect(transport);

  const categories = listCategories();
  const testContext = loadContextForCategory("animation");
  const contextStatus = testContext ? `OK (${categories.length} categories loaded)` : "FAILED";

  log.info("UE5 MCP Server started", {
    version: BRIDGE_VERSION,
    unrealUrl: CONFIG.unrealMcpUrl,
    timeoutMs: CONFIG.requestTimeoutMs,
    asyncEnabled: CONFIG.asyncEnabled,
    asyncTimeoutMs: CONFIG.asyncTimeoutMs,
    pollIntervalMs: CONFIG.pollIntervalMs,
    contextInjection: CONFIG.injectContext,
    contextSystem: contextStatus,
    contextCategories: categories,
    toolMode: CONFIG.toolMode,
    restrictedTools: CONFIG.allowedTools?.size ?? null,
    projectBinding: expectedProject !== null,
    serializeCalls: CONFIG.serializeCalls,
  });
}

main().catch((error) => {
  log.error("Fatal error", { error: error.message, stack: error.stack });
  process.exit(1);
});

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
} from "./lib.js";
import { describeTool, discoveryTools, isExposedTool, parseAllowedTools, searchCatalog } from "./tool-catalog.js";

const BRIDGE_VERSION = "1.4.0";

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
};

if (CONFIG.toolMode !== "full" && CONFIG.toolMode !== "discovery") {
  throw new Error("MCP_TOOL_MODE must be full or discovery");
}
const useDiscovery = CONFIG.toolMode === "discovery";
let lastFullCatalogNames = new Set();

// Bind CONFIG values to library functions for convenience
const fetchUnrealTools = async () => {
  const tools = await _fetchUnrealTools(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs);
  return tools?.filter((tool) => isExposedTool(tool?.name, CONFIG.allowedTools, useDiscovery)) ?? null;
};
const executeUnrealTool = (toolName, args) => _executeUnrealTool(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs, toolName, args);
const checkUnrealConnection = () => _checkUnrealConnection(CONFIG.unrealMcpUrl, CONFIG.requestTimeoutMs);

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
  if (useDiscovery) {
    return { tools: [statusTool, ...discoveryTools, contextTool] };
  }

  const status = await checkUnrealConnection();

  if (!status.connected) {
    log.info("Unreal not connected", { reason: status.reason });
    return {
      tools: [
        { ...statusTool, description: statusTool.description + " Currently disconnected. Start Unreal Editor with the toolkit enabled." },
      ],
    };
  }

  const unrealTools = await fetchUnrealTools();
  lastFullCatalogNames = new Set(unrealTools?.map((tool) => tool.name));
  const mcpTools = [
    { ...statusTool, description: `${statusTool.description} Connected to ${status.projectName || "Unknown Project"} (${status.engineVersion || "Unknown"}).` },
    ...(unrealTools ?? []).map((tool) => describeTool(tool, `unreal_${tool.name}`)),
    contextTool,
  ];

  log.info("Tools listed", { count: mcpTools.length, connected: true });
  return { tools: mcpTools };
});

// Handle call_tool request
server.setRequestHandler(CallToolRequestSchema, async (request) => {
  const { name, arguments: args } = request.params;

  if (useDiscovery && name === "unreal_tool_search") {
    const { query, limit = 5, read_only: readOnly = false } = args ?? {};
    if (typeof query !== "string" || !query.trim() || query.length > 256
      || !Number.isInteger(limit) || limit < 1 || limit > 12 || typeof readOnly !== "boolean") {
      return toolError("Use a nonempty query of up to 256 characters, a limit from 1 to 12, and an optional read_only boolean.");
    }
    const tools = await fetchUnrealTools();
    if (tools === null) return toolError("Could not read the editor tool catalog. Check unreal_status.");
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
    const tool = (await fetchUnrealTools())?.find((entry) => entry.name === toolName);
    if (!tool) return toolError(`Editor tool '${toolName}' is unavailable. Check unreal_status and search again.`);
    if (name === "unreal_tool_schema") return catalogResult({ tool: describeTool(tool) });
    return callEditorTool(toolName, toolArgs, request.params._meta?.progressToken);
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
    if (status.connected) {
      const unrealTools = await fetchUnrealTools();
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
        connected: true,
        project: status.projectName,
        project_directory: status.projectDirectory,
        process_id: status.processId,
        engine: status.engineVersion,
        toolkit_version: status.version,
        context_system: contextStatus,
        tool_summary: categories,
        total_tools: unrealTools?.length ?? null,
        message: unrealTools === null
          ? "Unreal Editor connected, but its tool catalog is unavailable."
          : "Unreal Editor connected. The catalog lists tools available to this bridge.",
      };

      if (brokenTools.length > 0) {
        response.broken_tools = brokenTools;
        response.message = `Unreal Editor connected. ${brokenTools.length} tool(s) have issues.`;
      }

      return { ...catalogResult(response), isError: unrealTools === null };
    } else {
      return {
        content: [
          {
            type: "text",
            text: JSON.stringify({
              connected: false,
              reason: status.reason,
              message: "Unreal Editor is not running or the plugin is not enabled. Please start Unreal Editor with the plugin.",
            }, null, 2),
          },
        ],
        isError: true,
      };
    }
  }

  // Strip "unreal_" prefix to get actual tool name
  const toolName = name.slice(7).toLowerCase();
  if (useDiscovery || !name.startsWith("unreal_") || !isExposedTool(toolName, CONFIG.allowedTools, false)) {
    throw unavailableTool(name);
  }
  if (!lastFullCatalogNames.has(toolName)) {
    const tools = await fetchUnrealTools();
    if (tools === null) return toolError("Could not read the editor tool catalog. Check unreal_status.");
    lastFullCatalogNames = new Set(tools.map((tool) => tool.name));
    if (!lastFullCatalogNames.has(toolName)) throw unavailableTool(name);
  }
  return callEditorTool(toolName, args, request.params._meta?.progressToken);
});

async function callEditorTool(toolName, args, progressToken) {
  // Tools excluded from auto-async: task_* tools are the async infrastructure itself
  const isTaskTool = toolName.startsWith("task_");

  let result;
  if (CONFIG.asyncEnabled && !isTaskTool) {
    const onProgress = progressToken !== undefined
      ? ({ progress, total, message }) => {
          server.notification({
            method: "notifications/progress",
            params: { progressToken, progress, total: total || 0, message },
          }).catch((error) => log.debug("Could not report progress", { error: error.message }));
        }
      : undefined;

    result = await _executeUnrealToolAsync(
      CONFIG.unrealMcpUrl,
      CONFIG.requestTimeoutMs,
      toolName,
      args,
      {
        onProgress,
        pollIntervalMs: CONFIG.pollIntervalMs,
        asyncTimeoutMs: CONFIG.asyncTimeoutMs,
      }
    );
  } else {
    result = await executeUnrealTool(toolName, args);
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
    : `Error: ${message}`;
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
  });
}

main().catch((error) => {
  log.error("Fatal error", { error: error.message, stack: error.stack });
  process.exit(1);
});

/**
 * UE5 MCP Server - Extracted Library Functions
 *
 * Pure/testable functions extracted from index.js.
 * Functions that previously read from the module-scoped CONFIG closure
 * now accept those values as explicit parameters.
 */

/**
 * Structured logging helper - writes to stderr to not interfere with MCP protocol
 */
export const log = {
  info: (msg, data) => console.error(`[INFO] ${msg}`, data ? JSON.stringify(data) : ""),
  error: (msg, data) => console.error(`[ERROR] ${msg}`, data ? JSON.stringify(data) : ""),
  debug: (msg, data) => process.env.DEBUG && console.error(`[DEBUG] ${msg}`, data ? JSON.stringify(data) : ""),
};

/**
 * Fetch with a deadline that also applies while reading the response body.
 * @param {string} url - URL to fetch
 * @param {object} options - fetch options
 * @param {number} timeoutMs - timeout in milliseconds
 */
export async function fetchWithTimeout(url, options = {}, timeoutMs = 30000) {
  return fetch(url, { ...options, redirect: "error", signal: AbortSignal.timeout(timeoutMs) });
}

/**
 * Fetch tools from the Unreal HTTP server
 * @param {string} baseUrl - Unreal MCP server base URL
 * @param {number} timeoutMs - request timeout in milliseconds
 */
export async function fetchUnrealTools(baseUrl, timeoutMs) {
  try {
    const response = await fetchWithTimeout(`${baseUrl}/mcp/tools`, {}, timeoutMs);
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}: ${response.statusText}`);
    }
    const data = await response.json();
    if (!Array.isArray(data?.tools)) throw new Error("Expected an editor tool catalog");
    return data.tools;
  } catch (error) {
    if (error.name === "TimeoutError" || error.name === "AbortError") {
      log.error("Request timeout fetching tools", { url: `${baseUrl}/mcp/tools` });
    } else {
      log.error("Failed to fetch tools from Unreal", { error: error.message });
    }
    return null;
  }
}

/**
 * Execute a tool via the Unreal HTTP server
 * @param {string} baseUrl - Unreal MCP server base URL
 * @param {number} timeoutMs - request timeout in milliseconds
 * @param {string} toolName - name of the tool to execute
 * @param {object} args - tool arguments
 */
export async function executeUnrealTool(baseUrl, timeoutMs, toolName, args) {
  const url = `${baseUrl}/mcp/tool/${toolName}`;
  try {
    const response = await fetchWithTimeout(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(args || {}),
    }, timeoutMs);

    const data = await response.json();
    log.debug("Tool executed", { tool: toolName, success: data.success });
    return data;
  } catch (error) {
    const errorMessage = error.name === "TimeoutError" || error.name === "AbortError"
      ? `Request timeout after ${timeoutMs}ms`
      : error.message;
    log.error("Tool execution failed", { tool: toolName, error: errorMessage });
    return {
      success: false,
      message: `Failed to execute tool: ${errorMessage}`,
    };
  }
}

/**
 * Check if Unreal Editor is running with the plugin
 * @param {string} baseUrl - Unreal MCP server base URL
 * @param {number} timeoutMs - request timeout in milliseconds
 */
export async function checkUnrealConnection(baseUrl, timeoutMs) {
  try {
    const response = await fetchWithTimeout(`${baseUrl}/mcp/status`, {}, timeoutMs);
    if (response.ok) {
      const data = await response.json();
      return { connected: true, ...data };
    }
    return { connected: false, reason: `HTTP ${response.status}` };
  } catch (error) {
    const reason = error.name === "TimeoutError" || error.name === "AbortError" ? "timeout" : error.message;
    return { connected: false, reason };
  }
}

/**
 * Convert Unreal tool parameter schema to MCP tool input schema
 * @param {Array} unrealParams - array of parameter descriptors from Unreal
 */
export function convertToMCPSchema(unrealParams) {
  const properties = Object.create(null);
  const required = [];

  for (const param of Array.isArray(unrealParams) ? unrealParams : []) {
    if (typeof param?.name !== "string" || !param.name) continue;
    const type = ["number", "integer", "boolean", "array", "object"].includes(param.type) ? param.type : "string";
    const prop = {
      type,
      description: param.description,
    };

    if (param.default !== undefined) {
      let value = param.default;
      if (type !== "string" && typeof value === "string") {
        try {
          value = JSON.parse(value);
        } catch {
          value = undefined;
        }
      }
      const matchesType = type === "array" ? Array.isArray(value)
        : type === "object" ? value !== null && typeof value === "object" && !Array.isArray(value)
          : type === "integer" ? Number.isInteger(value)
            : type === "number" ? Number.isFinite(value) : typeof value === type;
      if (matchesType) prop.default = value;
    }

    properties[param.name] = prop;

    if (param.required) {
      required.push(param.name);
    }
  }

  return {
    type: "object",
    properties,
    required: required.length > 0 ? required : undefined,
  };
}

/**
 * Sleep for a given number of milliseconds.
 * @param {number} ms - milliseconds to sleep
 */
export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Execute a tool via Unreal's async task queue (task_submit → poll task_status → task_result).
 * Falls back to synchronous execution only when the editor lacks task_submit.
 *
 * @param {string} baseUrl - Unreal MCP server base URL
 * @param {number} timeoutMs - per-request HTTP timeout in milliseconds
 * @param {string} toolName - name of the tool to execute
 * @param {object} args - tool arguments
 * @param {object} [options]
 * @param {function} [options.onProgress] - callback({progress, total, message})
 * @param {number}   [options.pollIntervalMs=2000] - poll interval
 * @param {number}   [options.asyncTimeoutMs=300000] - overall async timeout (5 min)
 */
export async function executeUnrealToolAsync(baseUrl, timeoutMs, toolName, args, options = {}) {
  const {
    onProgress,
    pollIntervalMs = 2000,
    asyncTimeoutMs = 300000,
  } = options;
  const deadline = performance.now() + asyncTimeoutMs;
  const remainingMs = () => Math.max(0, Math.floor(deadline - performance.now()));
  const executeLegacy = () => {
    const remaining = remainingMs();
    return remaining > 0
      ? executeUnrealTool(baseUrl, Math.min(timeoutMs, remaining), toolName, args)
      : { success: false, message: "Task deadline expired before synchronous execution" };
  };

  // Step 1: Submit task
  const submitBudget = remainingMs();
  if (submitBudget <= 0) {
    return { success: false, message: "Task deadline expired before submission" };
  }
  let taskId;
  try {
    const submitResponse = await fetchWithTimeout(`${baseUrl}/mcp/tool/task_submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tool_name: toolName,
        params: args || {},
        timeout_ms: asyncTimeoutMs,
      }),
    }, Math.min(timeoutMs, submitBudget));

    if (submitResponse.status === 404) {
      await submitResponse.body?.cancel();
      return executeLegacy();
    }
    const submitData = await submitResponse.json();
    if (submitResponse.status === 400 && submitData?.message === "Tool 'task_submit' not found") {
      return executeLegacy();
    }
    if (!submitResponse.ok || submitData?.success === false) {
      return { success: false, message: submitData?.message || submitData?.error || `Task submission failed (HTTP ${submitResponse.status})` };
    }
    taskId = submitData?.data?.task_id;
    if (submitData?.success !== true || typeof taskId !== "string" || !taskId) {
      return { success: false, message: "Task submission outcome is unknown: missing task identifier" };
    }
    log.debug("Task submitted", { tool: toolName, taskId });
  } catch (error) {
    return { success: false, message: `Task submission outcome is unknown: ${error.message}` };
  }

  // Step 2: Poll for completion
  let lastProgress = -1;

  while (remainingMs() > 0) {
    await sleep(Math.min(pollIntervalMs, remainingMs()));
    const remaining = remainingMs();
    if (remaining <= 0) break;

    let statusData;
    let taskStatus;
    try {
      const statusResponse = await fetchWithTimeout(`${baseUrl}/mcp/tool/task_status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task_id: taskId }),
      }, Math.min(timeoutMs, remaining));
      statusData = await statusResponse.json();
      if (statusResponse.status === 400 && statusData?.success === false) {
        return { success: false, message: `Could not track task ${taskId}: ${statusData.message || statusData.error || "invalid task status"}` };
      }
      taskStatus = statusData?.data?.status ?? statusData?.status;
      if (!statusResponse.ok || typeof taskStatus !== "string") {
        throw new Error(`Invalid task status response (HTTP ${statusResponse.status})`);
      }
    } catch (error) {
      log.error("task_status poll failed", { taskId, error: error.message });
      continue;
    }

    const progress = statusData.data?.progress;
    if (onProgress && Number.isFinite(progress) && progress >= 0 && progress > lastProgress) {
      lastProgress = progress;
      onProgress({ progress, total: statusData.data?.total ?? 100, message: statusData.data?.progress_message });
    }

    // Check for terminal states
    if (["completed", "failed", "cancelled", "timed_out"].includes(taskStatus)) {
      // Step 3: Retrieve result
      const resultBudget = remainingMs();
      if (resultBudget <= 0) break;
      try {
        const resultResponse = await fetchWithTimeout(`${baseUrl}/mcp/tool/task_result`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_id: taskId }),
        }, Math.min(timeoutMs, resultBudget));
        const resultData = await resultResponse.json();
        if (typeof resultData?.success !== "boolean") {
          throw new Error(`Invalid task result response (HTTP ${resultResponse.status})`);
        }
        log.debug("Task completed", { tool: toolName, taskId, status: taskStatus });
        // Unreal's task_result wraps the actual tool payload in FMCPAsyncTask metadata.
        const nativeTask = resultData.data;
        if (nativeTask?.task_id === taskId && nativeTask.tool_name === toolName
          && nativeTask.status === taskStatus && typeof nativeTask.success === "boolean") {
          const { data, ...task } = nativeTask;
          return { ...resultData, data, task };
        }
        return resultData;
      } catch (error) {
        log.error("task_result fetch failed", { taskId, error: error.message });
        return {
          success: false,
          message: `Task ${taskStatus} but failed to retrieve result: ${error.message}`,
        };
      }
    }
  }

  // Async timeout exceeded
  return {
    success: false,
    message: `Task timed out after ${asyncTimeoutMs}ms (task_id: ${taskId})`,
  };
}

/**
 * Convert Unreal tool annotations to MCP annotations format
 * @param {object} unrealAnnotations - annotation object from Unreal
 */
export function convertAnnotations(unrealAnnotations) {
  if (!unrealAnnotations) {
    return {
      readOnlyHint: false,
      destructiveHint: true,
      idempotentHint: false,
      openWorldHint: false,
    };
  }
  return {
    readOnlyHint: unrealAnnotations.readOnlyHint ?? false,
    destructiveHint: unrealAnnotations.destructiveHint ?? true,
    idempotentHint: unrealAnnotations.idempotentHint ?? false,
    openWorldHint: unrealAnnotations.openWorldHint ?? false,
  };
}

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

export class EditorChangedError extends Error {
  constructor() {
    super("The verified Unreal Editor process changed. Check unreal_status before making another call.");
  }
}

async function fetchEditorRequest(url, options, timeoutMs, editorPid, readBody = () => true) {
  if (!Number.isInteger(timeoutMs) || timeoutMs < 0 || timeoutMs > 2147483647) {
    throw new RangeError("Invalid editor HTTP timeout");
  }
  const headers = { ...options.headers };
  if (editorPid !== undefined) headers["X-UE-Editor-Pid"] = String(editorPid);
  const controller = new AbortController();
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      const error = new DOMException(`Editor HTTP request exceeded ${timeoutMs}ms`, "TimeoutError");
      reject(error);
      controller.abort(error);
    }, timeoutMs);
  });
  const request = async () => {
    const response = await fetch(url, { ...options, headers, redirect: "error", signal: controller.signal });
    if (editorPid !== undefined && response.status === 409) {
      controller.abort();
      throw new EditorChangedError();
    }
    const result = { ok: response.ok, status: response.status, statusText: response.statusText };
    if (readBody(response)) result.data = await response.json();
    else await response.body?.cancel();
    return result;
  };
  try {
    // Stop waiting even if the transport delays aborting a stalled body read.
    return await Promise.race([request(), deadline]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Fetch tools from the Unreal HTTP server
 * @param {string} baseUrl - Unreal MCP server base URL
 * @param {number} timeoutMs - request timeout in milliseconds
 */
export async function fetchUnrealTools(baseUrl, timeoutMs, editorPid) {
  try {
    const response = await fetchEditorRequest(`${baseUrl}/mcp/tools`, {}, timeoutMs, editorPid, (response) => response.ok);
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}: ${response.statusText}`);
    }
    const { data } = response;
    if (!Array.isArray(data?.tools)) throw new Error("Expected an editor tool catalog");
    return data.tools;
  } catch (error) {
    if (error instanceof EditorChangedError) throw error;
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
export async function executeUnrealTool(baseUrl, timeoutMs, toolName, args, editorPid) {
  const url = `${baseUrl}/mcp/tool/${toolName}`;
  try {
    const response = await fetchEditorRequest(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(args || {}),
    }, timeoutMs, editorPid);

    const { data } = response;
    log.debug("Tool executed", { tool: toolName, success: data.success });
    return data;
  } catch (error) {
    if (error instanceof EditorChangedError) return { success: false, message: error.message };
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
    const response = await fetchEditorRequest(`${baseUrl}/mcp/status`, {}, timeoutMs, undefined, (response) => response.ok);
    if (response.ok) {
      const { data } = response;
      if (data?.status !== "running") return { connected: false, reason: "Endpoint did not report a running toolkit" };
      return { ...data, connected: true };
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

const TERMINAL_TASK_STATES = new Set(["completed", "failed", "cancelled", "timed_out"]);
const ACTIVE_TASK_STATES = new Set(["pending", "running"]);

async function fetchTask(baseUrl, endpoint, timeoutMs, taskId, editorPid) {
  return fetchEditorRequest(`${baseUrl}/mcp/tool/${endpoint}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task_id: taskId }),
  }, timeoutMs, editorPid);
}

function matchesTask(task, taskId, toolName) {
  return task?.task_id === taskId && task.tool_name === toolName;
}

function isTaskResultResponse(response) {
  // The editor uses HTTP 400 for valid terminal failures as well as missing results.
  return response.ok || (response.status === 400 && response.data?.success === false);
}

function normalizeTaskResult(response, taskId, toolName, status) {
  if (!isTaskResultResponse(response)) return null;
  const result = response.data;
  // Unreal wraps the actual tool payload in FMCPAsyncTask metadata.
  const nativeTask = result?.data;
  if (!matchesTask(nativeTask, taskId, toolName) || nativeTask.status !== status
    || nativeTask.success !== (status === "completed") || result.success !== nativeTask.success) return null;
  const { data, ...task } = nativeTask;
  return { ...result, data, task };
}

export async function recoverUnrealTask(baseUrl, timeoutMs, receipt, editorPid) {
  const { task_id: taskId, tool_name: toolName } = receipt;
  const fail = (message) => ({ success: false, message, task: receipt });
  try {
    const statusResponse = await fetchTask(baseUrl, "task_status", timeoutMs, taskId, editorPid);
    const report = statusResponse.data;
    if (!statusResponse.ok || report?.success !== true) {
      return fail(`The editor could not read the recorded task: ${report?.message || `HTTP ${statusResponse.status}`}. It may have expired.`);
    }
    const task = report.data;
    if (!matchesTask(task, taskId, toolName)) {
      return fail("The editor returned status for a different task or tool.");
    }
    if (ACTIVE_TASK_STATES.has(task.status)) {
      return { success: true, message: `Editor task is ${task.status}.`, task };
    }
    if (!TERMINAL_TASK_STATES.has(task.status)) return fail("The editor returned an unknown task status.");

    const resultResponse = await fetchTask(baseUrl, "task_result", timeoutMs, taskId, editorPid);
    return normalizeTaskResult(resultResponse, taskId, toolName, task.status)
      ?? fail("The editor did not return a matching task result. It may have expired.");
  } catch (error) {
    return fail(`Could not recover the recorded task: ${error.message}`);
  }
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
 * @param {function} [options.onTaskSubmitted] - callback(taskId), true if initial progress was sent
 * @param {number}   [options.pollIntervalMs=2000] - poll interval
 * @param {number}   [options.asyncTimeoutMs=300000] - overall async timeout (5 min)
 */
export async function executeUnrealToolAsync(baseUrl, timeoutMs, toolName, args, options = {}) {
  const {
    onProgress,
    onTaskSubmitted,
    pollIntervalMs = 2000,
    asyncTimeoutMs = 300000,
    editorPid,
  } = options;
  const deadline = performance.now() + asyncTimeoutMs;
  const remainingMs = () => Math.max(0, Math.floor(deadline - performance.now()));
  const executeLegacy = () => {
    const remaining = remainingMs();
    return remaining > 0
      ? executeUnrealTool(baseUrl, Math.min(timeoutMs, remaining), toolName, args, editorPid)
      : { success: false, message: "Task deadline expired before synchronous execution" };
  };

  // Step 1: Submit task
  const submitBudget = remainingMs();
  if (submitBudget <= 0) {
    return { success: false, message: "Task deadline expired before submission" };
  }
  let taskId;
  try {
    const submitResponse = await fetchEditorRequest(`${baseUrl}/mcp/tool/task_submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tool_name: toolName,
        params: args || {},
        timeout_ms: asyncTimeoutMs,
      }),
    }, Math.min(timeoutMs, submitBudget), editorPid, (response) => response.status !== 404);

    if (submitResponse.status === 404) {
      return executeLegacy();
    }
    const submitData = submitResponse.data;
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
    if (editorPid !== undefined && !matchesTask(submitData.data, taskId, toolName)) {
      return { success: false, message: "Task submission outcome is unknown: acknowledgement named a different tool" };
    }
    log.debug("Task submitted", { tool: toolName, taskId });
  } catch (error) {
    if (error instanceof EditorChangedError) return { success: false, message: error.message };
    return { success: false, message: `Task submission outcome is unknown: ${error.message}` };
  }

  // Step 2: Poll for completion
  let lastProgress = onTaskSubmitted?.(taskId) ? 0 : -1;
  const task = { task_id: taskId, tool_name: toolName };
  const trackingFailed = (message) => ({ success: false, message, task });

  while (remainingMs() > 0) {
    await sleep(Math.min(pollIntervalMs, remainingMs()));
    const remaining = remainingMs();
    if (remaining <= 0) break;

    let statusData;
    let taskStatus;
    try {
      const statusResponse = await fetchTask(baseUrl, "task_status", Math.min(timeoutMs, remaining), taskId, editorPid);
      statusData = statusResponse.data;
      if (statusResponse.status === 400 && statusData?.success === false) {
        return trackingFailed(`Could not track task ${taskId}: ${statusData.message || statusData.error || "invalid task status"}`);
      }
      if (statusResponse.ok && editorPid !== undefined) {
        const snapshot = statusData?.data;
        if (statusData?.success !== true || !matchesTask(snapshot, taskId, toolName)
          || !(ACTIVE_TASK_STATES.has(snapshot.status) || TERMINAL_TASK_STATES.has(snapshot.status))) {
          return trackingFailed("The editor did not return a matching task status. The task outcome is unknown.");
        }
      }
      taskStatus = statusData?.data?.status ?? statusData?.status;
      if (!statusResponse.ok || typeof taskStatus !== "string") {
        throw new Error(`Invalid task status response (HTTP ${statusResponse.status})`);
      }
    } catch (error) {
      if (error instanceof EditorChangedError) return trackingFailed(error.message);
      log.error("task_status poll failed", { taskId, error: error.message });
      continue;
    }

    const progress = statusData.data?.progress;
    if (onProgress && Number.isFinite(progress) && progress >= 0 && progress > lastProgress) {
      lastProgress = progress;
      onProgress({ progress, total: statusData.data?.total ?? 100, message: statusData.data?.progress_message });
    }

    // Check for terminal states
    if (TERMINAL_TASK_STATES.has(taskStatus)) {
      // Step 3: Retrieve result
      const resultBudget = remainingMs();
      if (resultBudget <= 0) break;
      try {
        const resultResponse = await fetchTask(baseUrl, "task_result", Math.min(timeoutMs, resultBudget), taskId, editorPid);
        const normalized = normalizeTaskResult(resultResponse, taskId, toolName, taskStatus);
        if (normalized) return normalized;

        const resultData = resultResponse.data;
        if (editorPid !== undefined || !isTaskResultResponse(resultResponse) || typeof resultData?.success !== "boolean") {
          throw new Error(`The editor did not return a matching task result (HTTP ${resultResponse.status})`);
        }
        log.debug("Task completed", { tool: toolName, taskId, status: taskStatus });
        return resultData.success ? resultData : { ...resultData, task };
      } catch (error) {
        if (error instanceof EditorChangedError) return trackingFailed(error.message);
        log.error("task_result fetch failed", { taskId, error: error.message });
        return trackingFailed(`Task ${taskStatus} but failed to retrieve result: ${error.message}`);
      }
    }
  }

  return trackingFailed(`The bridge stopped waiting after ${asyncTimeoutMs}ms; the editor task outcome is unknown (task_id: ${taskId}).`);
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

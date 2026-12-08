import { realpath, stat } from "node:fs/promises";
import { extname, isAbsolute, resolve } from "node:path";

function normalizedPath(value) {
  const path = resolve(value);
  return process.platform === "win32" ? path.toLowerCase() : path;
}

export async function loadExpectedProject(projectFile, editorUrl) {
  if (projectFile === undefined) return null;
  if (!isAbsolute(projectFile) || extname(projectFile).toLowerCase() !== ".uproject") {
    throw new Error("MCP_EXPECTED_PROJECT_FILE must be an absolute path to a .uproject file.");
  }
  const url = new URL(editorUrl);
  if (url.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(url.hostname)
    || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Project-bound mode requires a loopback HTTP origin for UNREAL_MCP_URL.");
  }

  const physicalPath = await realpath(projectFile);
  if (!(await stat(physicalPath)).isFile()) {
    throw new Error("MCP_EXPECTED_PROJECT_FILE must point to a file.");
  }
  // Accept either spelling of the locally configured path without opening paths supplied by the editor.
  return { file: physicalPath, paths: new Set([normalizedPath(projectFile), normalizedPath(physicalPath)]) };
}

export function verifyEditorTarget(status, project) {
  if (project === null) return {};
  if (!status.connected) {
    return { error: `Unreal Editor is disconnected: ${status.reason || "toolkit status unavailable"}.` };
  }
  if (typeof status.projectFile !== "string" || !isAbsolute(status.projectFile)
    || status.capabilities?.editorPidBinding !== true
    || !Number.isSafeInteger(status.processId) || status.processId < 2 || status.processId > 4294967295) {
    return { error: "Editor status does not support project binding. Use a current toolkit plugin on this port." };
  }
  if (!project.paths.has(normalizedPath(status.projectFile))) {
    return { error: `The editor is running a different project. Expected '${project.file}', received '${status.projectFile}'.` };
  }
  return { editorPid: status.processId };
}

export function createCallQueue(serialize) {
  let tail = Promise.resolve();
  let pending = 0;
  return (operation, signal) => {
    const start = () => {
      signal?.throwIfAborted();
      return operation();
    };
    if (!serialize) return start();
    if (pending >= 32) return null;

    pending++;
    const result = tail.then(start).finally(() => { pending--; });
    tail = result.catch(() => {});
    return result;
  };
}

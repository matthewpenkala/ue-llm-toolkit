import { realpath, stat } from "node:fs/promises";
import { extname, isAbsolute, resolve } from "node:path";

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
  return { file: physicalPath, paths: new Set([resolve(projectFile), resolve(physicalPath)]) };
}

export async function verifyEditorTarget(status, project) {
  if (project === null) return {};
  if (!status.connected) {
    return { error: `Unreal Editor is disconnected: ${status.reason || "toolkit status unavailable"}.` };
  }
  if (typeof status.projectFile !== "string" || !isAbsolute(status.projectFile)
    || status.capabilities?.editorPidBinding !== true
    || !Number.isSafeInteger(status.processId) || status.processId < 2 || status.processId > 4294967295) {
    return { error: "Editor status does not support project binding. Use a current toolkit plugin on this port." };
  }
  const reportedPath = resolve(status.projectFile);
  if (project.paths.has(reportedPath)) return { editorPid: status.processId };
  if (process.platform === "win32"
    && [...project.paths].some((path) => path.toLowerCase() === reportedPath.toLowerCase())) {
    // Windows supports both case-sensitive directories and case-insensitive aliases.
    // Resolve only case variants of the configured path, then compare canonical names exactly.
    const physicalPath = await realpath(reportedPath).catch(() => null);
    if (physicalPath === project.file) return { editorPid: status.processId };
  }
  return { error: `The editor is running a different project. Expected '${project.file}', received '${status.projectFile}'.` };
}

export function createCallQueue(serialize) {
  const waiting = [];
  let active = false;
  return (operation, signal) => {
    signal?.throwIfAborted();
    if (!serialize) return operation();
    if (waiting.length >= 31) return null;

    return new Promise((resolve, reject) => {
      const cancel = () => {
        waiting.splice(waiting.indexOf(start), 1);
        reject(signal.reason);
      };
      const start = async () => {
        signal?.removeEventListener("abort", cancel);
        active = true;
        try {
          signal?.throwIfAborted();
          resolve(await operation());
        } catch (error) {
          reject(error);
        } finally {
          active = false;
          waiting.shift()?.();
        }
      };
      if (active) {
        waiting.push(start);
        signal?.addEventListener("abort", cancel, { once: true });
      } else {
        start();
      }
    });
  };
}

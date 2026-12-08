const TASK_ID = /^[A-Za-z0-9_-]{1,128}$/;
const RECEIPT_LIMIT = 128;

export const recoveryTool = {
  name: "unreal_recover_task",
  description: "Read the status or terminal result of a task acknowledged by this bridge and the verified editor. Use its task_id after losing the original response. Does not submit or repeat editor commands.",
  inputSchema: {
    type: "object",
    properties: { task_id: { type: "string", minLength: 1, maxLength: 128 } },
    required: ["task_id"],
  },
  annotations: {
    readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false,
  },
};

export function createTaskRecovery(acquireTarget, readTask) {
  const receipts = new Map();
  return {
    remember(taskId, toolName, editorPid) {
      if (!Number.isSafeInteger(editorPid) || typeof taskId !== "string" || !TASK_ID.test(taskId)) return false;
      receipts.delete(taskId);
      receipts.set(taskId, { task_id: taskId, tool_name: toolName, editorPid });
      if (receipts.size > RECEIPT_LIMIT) receipts.delete(receipts.keys().next().value);
      return true;
    },
    async recover(taskId) {
      if (typeof taskId !== "string" || !TASK_ID.test(taskId)) {
        return { success: false, message: "Use the task_id from an acknowledged editor submission." };
      }
      const receipt = receipts.get(taskId);
      if (!receipt) {
        return {
          success: false,
          message: "This bridge has no matching receipt. The task may belong to another bridge or its receipt may have been evicted.",
        };
      }
      const { editorPid, ...task } = receipt;
      const target = await acquireTarget();
      if (target.error) return { success: false, message: target.error, task };
      if (editorPid !== target.editorPid) {
        return { success: false, message: "The verified editor process changed since this task was submitted.", task };
      }
      return readTask(task, editorPid);
    },
  };
}

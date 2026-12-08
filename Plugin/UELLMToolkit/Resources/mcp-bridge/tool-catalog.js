import { convertAnnotations, convertToMCPSchema } from "./lib.js";

const TOOL_NAME = /^[a-z0-9_-]{1,96}$/;
const COMMON_WORDS = new Set([
  "a", "an", "and", "can", "editor", "engine", "for", "from", "how", "i", "in",
  "is", "me", "my", "of", "on", "or", "the", "to", "tool", "unreal", "with",
]);
const ALIASES = new Map([
  ["abp", "animation blueprint"],
  ["bp", "blueprint"],
  ["fps", "frame performance"],
  ["playtest", "gameplay pie"],
  ["umg", "widget"],
]);

const readOnly = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
};

const nameParameter = {
  type: "string",
  description: "Exact Unreal tool name from unreal_tool_search, such as blueprint_query.",
};

export const discoveryTools = [
  {
    name: "unreal_tool_search",
    description: "Find Unreal Editor tools by name, operation, or keywords. Search before requesting a tool schema or calling a tool.",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", minLength: 1, maxLength: 256, description: "A short task description or tool name." },
        limit: { type: "integer", minimum: 1, maximum: 12, default: 5 },
        read_only: { type: "boolean", description: "Return only tools annotated as read-only." },
      },
      required: ["query"],
    },
    annotations: readOnly,
  },
  {
    name: "unreal_tool_schema",
    description: "Read one Unreal Editor tool's parameter schema, operation descriptions, and behavior hints.",
    inputSchema: {
      type: "object",
      properties: { name: nameParameter },
      required: ["name"],
    },
    annotations: readOnly,
  },
  {
    name: "unreal_tool_call",
    description: "Call an available Unreal Editor tool using the exact name and arguments from its schema. The selected tool may change assets or editor state.",
    inputSchema: {
      type: "object",
      properties: { name: nameParameter, arguments: { type: "object" } },
      required: ["name"],
    },
    annotations: {
      readOnlyHint: false,
      destructiveHint: true,
      idempotentHint: false,
      openWorldHint: true,
    },
  },
];

export function parseAllowedTools(value) {
  if (value === undefined) return null;
  const names = value.split(",").map((name) => name.trim()).filter(Boolean);
  if (names.some((name) => !TOOL_NAME.test(name) || name.startsWith("task_"))) {
    throw new Error("MCP_ALLOWED_TOOLS requires comma-separated raw editor tool names. Task queue tools are internal when a filter is set.");
  }
  return new Set(names);
}

export function isExposedTool(name, allowlist, discovery) {
  return typeof name === "string" && TOOL_NAME.test(name)
    && (!discovery || !name.startsWith("task_"))
    && (allowlist === null || allowlist.has(name));
}

export function describeTool(tool, name = tool.name) {
  return {
    name,
    description: `[Unreal Editor] ${typeof tool.description === "string" ? tool.description : ""}`,
    inputSchema: convertToMCPSchema(tool.parameters),
    // Older plugins incorrectly advertised the generic dispatcher as read-only.
    annotations: convertAnnotations(tool.name === "task_submit" ? { openWorldHint: true } : tool.annotations),
  };
}

function words(value) {
  return String(value ?? "").replace(/([a-z0-9])([A-Z])/g, "$1 $2").toLowerCase().match(/[a-z0-9]+/g) || [];
}

function canonicalTerm(word) {
  if (word.length > 4 && word.endsWith("ies")) return word.slice(0, -3) + "y";
  if (word.length > 3 && word.endsWith("s") && !/(ss|us|is)$/.test(word)) return word.slice(0, -1);
  return word;
}

function terms(value) {
  return new Set(words(value).map(canonicalTerm));
}

export function searchCatalog(tools, query, { limit = 5, readOnly = false } = {}) {
  const normalized = query.trim().toLowerCase();
  const queryTerms = [...new Set(words(query).filter((word) => !COMMON_WORDS.has(word))
    .flatMap((word) => [word, ...words(ALIASES.get(word))]).map(canonicalTerm))];

  const matches = [];
  for (const tool of tools) {
    const annotations = convertAnnotations(tool.annotations);
    if (readOnly && !annotations.readOnlyHint) continue;

    const description = typeof tool.description === "string" ? tool.description : "";
    const summary = description.trim().split(/\r?\n/, 1)[0].slice(0, 200);
    const nameTerms = terms(tool.name);
    const summaryTerms = terms(summary);
    const operationTerms = terms((description.match(/'([a-z][a-z0-9_]+)'/gi) || []).join(" "));
    const parameterTerms = terms(Array.isArray(tool.parameters) ? tool.parameters.map((parameter) => parameter?.name).join(" ") : "");
    const bodyTerms = terms(description);
    const exact = normalized === tool.name || normalized === `unreal_${tool.name}`;
    let score = 0;
    let covered = 0;
    for (const term of queryTerms) {
      const weight = nameTerms.has(term) ? 12
        : summaryTerms.has(term) ? 6
          : operationTerms.has(term) ? 5
            : parameterTerms.has(term) ? 4
              : bodyTerms.has(term) ? 1 : 0;
      score += weight;
      if (weight > 0) covered++;
    }
    if (exact || score > 0) {
      matches.push({ exact, covered, score, name: tool.name, summary, readOnlyHint: annotations.readOnlyHint });
    }
  }

  matches.sort((a, b) => Number(b.exact) - Number(a.exact)
    || b.covered - a.covered || b.score - a.score
    || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));

  return matches.slice(0, limit).map(({ name, summary, readOnlyHint }) => ({ name, summary, readOnlyHint }));
}

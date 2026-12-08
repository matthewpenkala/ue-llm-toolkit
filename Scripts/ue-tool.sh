#!/usr/bin/env bash
# ue-tool.sh — Token-efficient wrapper for UE LLM Toolkit plugin tools
# Usage:
#   ue-tool.sh list                     — list all tool names
#   ue-tool.sh help <tool>              — show tool params (from live plugin)
#   ue-tool.sh call <tool> '<json>'     — call a tool (compact output)
#   ue-tool.sh call --raw <tool> '<json>' — call a tool (raw JSON output)
#   ue-tool.sh generate-ref             — regenerate tool reference markdown
#   ue-tool.sh save                     — save all assets via plugin
#   ue-tool.sh close [--force]          — save + graceful editor shutdown
#   ue-tool.sh launch                   — start editor, optionally wait for plugin
#   ue-tool.sh restart [--force]        — close + launch
#   ue-tool.sh status                   — report editor, plugin and VS (Windows) or game (Mac/Linux) state
#
# Mac/Linux: close and restart refuse while a standalone game is running; --force overrides.

set -euo pipefail

PORT=3000
if [[ "${1:-}" == "--port" ]]; then
    PORT="${2:?'--port requires a port number'}"
    shift 2
fi

if [[ ! "$PORT" =~ ^[1-9][0-9]{0,4}$ ]] || (( PORT > 65535 )); then
    echo "[ERROR] Port must be between 1 and 65535." >&2
    exit 1
fi

BASE_URL="http://127.0.0.1:$PORT"
TOOLS_ENDPOINT="$BASE_URL/mcp/tools"
STATUS_ENDPOINT="$BASE_URL/mcp/status"
TOOL_ENDPOINT="$BASE_URL/mcp/tool"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
GRACEFUL_TIMEOUT=30
PLUGIN_WAIT_TIMEOUT=120
EDITOR_PROCESS="UnrealEditor"

PLATFORM="$(uname -s)"
case "$PLATFORM" in
    MINGW*|MSYS*|CYGWIN*) IS_WINDOWS=true ;;
    *) IS_WINDOWS=false ;;
esac

# --- Editor/project detection ---

# Auto-detect .uproject in the current working directory or parent
find_uproject() (
    local dir="$PWD"
    local projects
    shopt -s nullglob
    while [[ -n "$dir" ]]; do
        projects=("$dir"/*.uproject)
        if [[ ${projects[1]+set} ]]; then
            echo "[ERROR] More than one .uproject in $dir." >&2
            return 1
        fi
        if [[ -f "${projects[0]:-}" ]]; then
            printf '%s\n' "${projects[0]}"
            return 0
        fi
        [[ "$dir" == / ]] && break
        dir="$(dirname "$dir")"
    done
    return 1
)

require_uproject() {
    find_uproject || {
        echo "[ERROR] No unique .uproject found. Run from your project directory." >&2
        return 1
    }
}

# Auto-detect UE editor path
find_editor() {
    local uproject="$1" editor version
    if [[ -n "${UE_EDITOR:-}" ]]; then
        editor="$UE_EDITOR"
    else
        version=$(sed -n 's/.*"EngineAssociation"[[:space:]]*:[[:space:]]*"\([0-9][0-9]*\.[0-9][0-9]*\)".*/\1/p' "$uproject")
        [[ -n "$version" ]] || return 1
        if [[ "$IS_WINDOWS" == true ]]; then
            editor="${PROGRAMFILES:-C:/Program Files}/Epic Games/UE_$version/Engine/Binaries/Win64/UnrealEditor.exe"
        elif [[ "$PLATFORM" == Darwin ]]; then
            editor="/Users/Shared/Epic Games/UE_$version/Engine/Binaries/Mac/UnrealEditor.app/Contents/MacOS/UnrealEditor"
        else
            return 1
        fi
    fi
    [[ -f "$editor" ]] || return 1
    printf '%s\n' "$editor"
}

is_running() {
    tasklist //FI "IMAGENAME eq $1" //NH 2>/dev/null | grep -qi "$1"
}

# List UE process PIDs on Mac/Linux. Standalone games run the same binary with
# -game or -server, so the argument picks "editor" or "game".
ue_pids() {
    local kind="$1" pid cmd
    for pid in $(pgrep -x "$EDITOR_PROCESS" || true); do
        cmd=$(ps -o command= -p "$pid" || true)
        [[ -n "$cmd" ]] || continue
        case "$cmd " in
            *" -game "*|*" -server "*) [[ "$kind" == game ]] && echo "$pid" ;;
            *" -run="*|*" -run "*) continue ;;
            *) [[ "$kind" == editor ]] && echo "$pid" ;;
        esac
    done
    return 0
}

editor_pids() {
    if [[ "$IS_WINDOWS" == true ]]; then
        tasklist //FI "IMAGENAME eq UnrealEditor.exe" //FO CSV //NH 2>/dev/null |
            awk -F'","' 'tolower($1) == "\"unrealeditor.exe" && $2 ~ /^[0-9]+$/ { print $2 }'
    else
        ue_pids editor
    fi
}

editor_running() { [[ -n "$(editor_pids)" ]]; }

editor_pid_running() { editor_pids | grep -Fx -- "$1" > /dev/null; }

vs_running() { is_running "devenv.exe"; }

# UE treats SIGTERM as an exit request, but a second one exits hard: send it only once.
request_editor_exit() {
    if [[ "$IS_WINDOWS" == true ]]; then
        taskkill //PID "$1" > /dev/null 2>&1
    else
        kill -TERM "$1"
    fi
}

force_kill_editor() {
    if [[ "$IS_WINDOWS" == true ]]; then
        taskkill //F //PID "$1" > /dev/null 2>&1
    else
        kill -KILL "$1"
    fi
}

plugin_responding() {
    curl --noproxy 127.0.0.1 -fs --max-time 3 "$STATUS_ENDPOINT" > /dev/null 2>&1
}

check_connectivity() {
    if ! plugin_responding; then
        echo "[ERROR] Plugin not responding — make sure the editor is running." >&2
        exit 1
    fi
}

# Match the endpoint to this project before any process lifecycle action.
project_editor_pid() {
    local uproject="$1" py status pid
    py=$(check_python)
    if [[ -z "$py" ]]; then
        echo "[ERROR] Python 3 is required to verify the editor project." >&2
        return 1
    fi
    status=$(curl --noproxy 127.0.0.1 -fsS --max-time 3 "$STATUS_ENDPOINT") || {
        echo "[ERROR] Could not verify the editor project on port $PORT." >&2
        return 1
    }
    pid=$("$py" -c '
import json, os, sys

try:
    data = json.load(sys.stdin.buffer)
    if not isinstance(data, dict):
        raise ValueError("Expected a status object")
    actual = data.get("projectDirectory")
    if not isinstance(actual, str) or not os.path.isabs(actual):
        raise ValueError("Expected an absolute project directory")
    expected = sys.argv[1]
    reported_file = data.get("projectFile")
    if reported_file is None:
        # Older Toolkit status only supplies a directory.
        reported_directory = os.path.normcase(os.path.realpath(actual))
        expected_directory = os.path.normcase(os.path.realpath(os.path.dirname(expected)))
        matches_project = reported_directory == expected_directory
    else:
        if not isinstance(reported_file, str) or not os.path.isabs(reported_file):
            raise ValueError("Expected an absolute project file")
        # Resolve filesystem aliases without folding distinct names on case-sensitive volumes.
        matches_project = os.path.realpath(reported_file) == os.path.realpath(expected)
except (ValueError, OSError):
    sys.exit("[ERROR] Invalid toolkit status response. Cannot verify the editor project.")

if data.get("status") != "running":
    sys.exit("[ERROR] The toolkit endpoint did not report a running editor.")
if not matches_project:
    sys.exit("[ERROR] The toolkit endpoint belongs to a different project.")
pid = data.get("processId")
if type(pid) is not int or not 1 < pid <= 4294967295:
    sys.exit("[ERROR] The toolkit endpoint must report a valid editor process ID.")
print(pid)
' "$uproject" <<< "$status") || return 1

    if ! editor_pid_running "$pid"; then
        echo "[ERROR] The toolkit process $pid is not a running editor." >&2
        return 1
    fi
    printf '%s\n' "$pid"
}

check_python() {
    # py (Windows Python Launcher) is most reliable — never triggers Store stub
    if command -v py &> /dev/null 2>&1 && py --version &> /dev/null 2>&1; then
        echo "py"
    elif command -v python3 &> /dev/null 2>&1; then
        echo "python3"
    elif command -v python &> /dev/null 2>&1; then
        echo "python"
    else
        # Windows: search common install locations when nothing is in PATH
        for p in \
            "/c/Users/$USER/AppData/Local/Programs/Python/Python3"*/python.exe \
            "/c/Python3"*/python.exe \
            "/c/Program Files/Python3"*/python.exe; do
            if [[ -f "$p" ]] 2>/dev/null; then
                echo "$p"
                return
            fi
        done
        echo ""
    fi
}

cmd_list() {
    local py
    py=$(check_python)

    if [[ -n "$py" ]]; then
        curl -s --max-time 10 "$TOOLS_ENDPOINT" | "$py" -c "
import json, sys
data = json.load(sys.stdin)
tools = data if isinstance(data, list) else data.get('tools', [])
for t in sorted(tools, key=lambda x: x.get('name','')):
    print(t.get('name',''))
"
    else
        # Fallback: raw curl (user can parse)
        echo "[WARN] Python not available — showing raw JSON" >&2
        curl -s --max-time 10 "$TOOLS_ENDPOINT"
    fi
}

cmd_help() {
    local tool_name="$1"
    local py
    py=$(check_python)

    if [[ -z "$py" ]]; then
        echo "[ERROR] Python required for 'help' command." >&2
        exit 1
    fi

    curl -s --max-time 10 "$TOOLS_ENDPOINT" | "$py" -c "
import json, sys

tool_name = sys.argv[1]
data = json.load(sys.stdin)
tools = data if isinstance(data, list) else data.get('tools', [])

match = None
for t in tools:
    if t.get('name') == tool_name:
        match = t
        break

if not match:
    print(f'[ERROR] Tool \"{tool_name}\" not found.', file=sys.stderr)
    print('Available tools:', file=sys.stderr)
    for t in sorted(tools, key=lambda x: x.get('name','')):
        print(f'  {t.get(\"name\",\"\")}', file=sys.stderr)
    sys.exit(1)

desc = match.get('description', 'No description')
# Show first line as title, rest as body
desc_lines = desc.split('\\n')
print(f'{tool_name} — {desc_lines[0]}')
if len(desc_lines) > 1:
    print('\\n'.join(desc_lines[1:]))
print()

# Support both formats:
# 1. Plugin format: 'parameters' array of {name, type, required, description, default}
# 2. MCP format: 'inputSchema.properties' object
params_array = match.get('parameters', [])
schema = match.get('inputSchema', match.get('input_schema', {}))
props = schema.get('properties', {})
schema_required = set(schema.get('required', []))

# Normalize to list of dicts
params = []
if params_array and isinstance(params_array, list):
    params = params_array
elif props:
    for k, v in props.items():
        p = dict(v)
        p['name'] = k
        p['required'] = k in schema_required
        params.append(p)

if not params:
    print('No parameters.')
    sys.exit(0)

req_params = [p for p in params if p.get('required')]
opt_params = [p for p in params if not p.get('required')]

if req_params:
    print('Required:')
    for p in sorted(req_params, key=lambda x: x.get('name','')):
        pname = p.get('name', '?')
        ptype = p.get('type', '?')
        pdesc = p.get('description', '')
        enum = p.get('enum')
        if enum:
            pdesc += f\" [{', '.join(str(e) for e in enum)}]\"
        print(f'  {pname} ({ptype}) — {pdesc}')
    print()

if opt_params:
    print('Optional:')
    for p in sorted(opt_params, key=lambda x: x.get('name','')):
        pname = p.get('name', '?')
        ptype = p.get('type', '?')
        pdesc = p.get('description', '')
        default = p.get('default')
        enum = p.get('enum')
        if enum:
            pdesc += f\" [{', '.join(str(e) for e in enum)}]\"
        if default is not None:
            pdesc += f' [default: {default}]'
        print(f'  {pname} ({ptype}) — {pdesc}')
" "$tool_name"
}

cmd_call() {
    local raw_mode=false
    local save_path=""
    while [[ "${1:-}" == --* ]]; do
        case "$1" in
            --raw) raw_mode=true; shift ;;
            --save) save_path="$2"; shift 2 ;;
            *) break ;;
        esac
    done
    local tool_name="$1"
    local json_body="${2-}"
    [[ -n "$json_body" ]] || json_body='{}'

    check_connectivity

    local response
    local http_code
    response=$(curl -s --max-time 15 -w '\n%{http_code}' -X POST "$TOOL_ENDPOINT/$tool_name" \
        -H "Content-Type: application/json" \
        -d "$json_body")

    http_code=$(echo "$response" | tail -1)
    local body
    body=$(echo "$response" | sed '$d')

    # Compact output by default, --raw for full JSON
    if [[ "$raw_mode" == false ]]; then
        local py
        py=$(check_python)
        if [[ -n "$py" ]]; then
            echo "$body" | UE_TOOL_SAVE_IMAGE="$save_path" "$py" "$SCRIPT_DIR/json-compact.py"
        else
            echo "$body"
        fi
    else
        echo "$body"
    fi

    # Check for tool-level failure
    if grep -Eq '"success"[[:space:]]*:[[:space:]]*false' <<< "$body"; then
        exit 1
    fi

    # Check for HTTP errors
    if [[ "$http_code" -ge 400 ]]; then
        exit 1
    fi
}

save_assets() {
    local pid="$1" py resp
    py=$(check_python)
    if [[ -z "$py" ]]; then
        echo "[ERROR] Python 3 is required to verify the save result." >&2
        return 1
    fi
    echo "[SAVE] Saving all assets..."
    resp=$(curl --noproxy 127.0.0.1 -sS --max-time 30 -w '\n%{http_code}' -X POST "$TOOL_ENDPOINT/asset" \
        -H "Content-Type: application/json" \
        -H "X-UE-Editor-Pid: $pid" \
        -d '{"operation":"save_all"}') || {
        echo "[ERROR] Save request failed or timed out" >&2
        return 1
    }
    if ! "$py" -c '
import json, sys

http_code = "unknown"
try:
    body, status = sys.stdin.buffer.read().rstrip().rsplit(b"\n", 1)
    if len(status) != 3 or not status.isdigit():
        raise ValueError("Expected an HTTP status code")
    http_code = status.decode("ascii")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("Expected a response object")
except ValueError:
    sys.exit(f"[ERROR] Invalid save response (HTTP {http_code}).")
message = data.get("message") or data.get("error") or "unknown error"
if not http_code.startswith("2") or data.get("success") is not True:
    sys.exit(f"[ERROR] Save failed (HTTP {http_code}): {message}")
details = data.get("data")
failed_count = details.get("failed_count") if isinstance(details, dict) else None
if type(failed_count) not in (int, float) or not 0 <= failed_count <= 2147483647 or failed_count % 1:
    sys.exit("[ERROR] Save response did not report a valid failure count.")
if failed_count:
    sys.exit(f"[ERROR] Save incomplete: {message}")
' <<< "$resp"; then
        return 1
    fi
    echo "[SAVE] Done"
}

cmd_save() {
    local uproject pid
    uproject=$(require_uproject) || return 1
    pid=$(project_editor_pid "$uproject") || return 1
    save_assets "$pid"
}

cmd_close() {
    local force="${1:-}"

    if ! editor_running; then
        echo "[CLOSE] Editor not running"
        return 0
    fi

    if [[ "$IS_WINDOWS" == false && "$force" != "--force" ]]; then
        local game_pids
        game_pids=$(ue_pids game)
        if [[ -n "$game_pids" ]]; then
            echo "[ERROR] Standalone game running (PID $(echo $game_pids)) — closing the editor may stop it" >&2
            echo "[ERROR] Stop the game first, or pass --force" >&2
            return 1
        fi
    fi

    local uproject pid verified_pid
    uproject=$(require_uproject) || return 1
    pid=$(project_editor_pid "$uproject") || return 1
    save_assets "$pid" || return 1
    verified_pid=$(project_editor_pid "$uproject") || return 1
    if [[ "$pid" != "$verified_pid" ]]; then
        echo "[ERROR] The editor process changed after the save request." >&2
        return 1
    fi

    echo "[CLOSE] Requesting graceful editor shutdown..."
    if ! request_editor_exit "$pid" && editor_pid_running "$pid"; then
        echo "[WARN] The editor did not accept the shutdown request." >&2
    fi

    local waited=0
    while editor_pid_running "$pid" && [ $waited -lt $GRACEFUL_TIMEOUT ]; do
        sleep 2
        waited=$((waited + 2))
    done

    if editor_pid_running "$pid"; then
        if [[ "$force" != "--force" ]]; then
            echo "[ERROR] Editor still running after ${GRACEFUL_TIMEOUT}s." >&2
            return 1
        fi
        verified_pid=$(project_editor_pid "$uproject") || return 1
        if [[ "$pid" != "$verified_pid" ]]; then
            echo "[ERROR] The editor process changed during shutdown." >&2
            return 1
        fi
        echo "[CLOSE] Terminating the verified editor process $pid..."
        force_kill_editor "$pid" || return 1
        sleep 3
    fi

    if editor_pid_running "$pid"; then
        echo "[ERROR] Failed to close editor" >&2
        return 1
    fi
    echo "[CLOSE] Editor stopped"
}

cmd_launch() {
    local uproject editor deadline
    uproject=$(require_uproject) || return 1

    if editor_running; then
        echo "[LAUNCH] Editor already running"
    else
        editor=$(find_editor "$uproject") || {
            echo "[ERROR] Could not find the editor for this project's EngineAssociation. Set UE_EDITOR to its executable." >&2
            return 1
        }
        echo "[LAUNCH] Project: $uproject"
        if [[ "$editor" == */Contents/MacOS/* ]]; then
            # Without -n, open activates an existing standalone instance of the app.
            open -n "${editor%%/Contents/MacOS/*}" --args "$uproject" "-MCPPort=$PORT" || return 1
        else
            "$editor" "$uproject" "-MCPPort=$PORT" &>/dev/null &
            disown
        fi
    fi

    echo "[LAUNCH] Waiting for plugin connectivity..."
    deadline=$((SECONDS + PLUGIN_WAIT_TIMEOUT))
    while (( SECONDS < deadline )); do
        if plugin_responding; then
            project_editor_pid "$uproject" > /dev/null || return 1
            echo "[LAUNCH] Editor running, plugin ready"
            return 0
        fi
        sleep 2
    done
    echo "[ERROR] Could not verify the editor after ${PLUGIN_WAIT_TIMEOUT}s." >&2
    return 1
}

cmd_restart() {
    cmd_close "${1:-}" || return 1
    cmd_launch
}

cmd_status() {
    local ed="not running" plug="not responding"
    editor_running && ed="running"
    plugin_responding && plug="responding"
    if [[ "$IS_WINDOWS" == true ]]; then
        local vs="not running"
        vs_running && vs="running"
        echo "[STATUS] Editor: $ed | VS: $vs | Plugin: $plug"
    else
        local game="not running"
        [[ -n "$(ue_pids game)" ]] && game="running"
        echo "[STATUS] Editor: $ed | Game: $game | Plugin: $plug"
    fi
}

cmd_generate_ref() {
    local py
    py=$(check_python)

    if [[ -z "$py" ]]; then
        echo "[ERROR] Python required for 'generate-ref' command." >&2
        exit 1
    fi

    check_connectivity

    local output_file="${2:-ue-tool-reference.md}"

    curl -s --max-time 10 "$TOOLS_ENDPOINT" | "$py" -c "
import json, sys
from datetime import datetime

data = json.load(sys.stdin)
tools = data if isinstance(data, list) else data.get('tools', [])
tools = sorted(tools, key=lambda x: x.get('name',''))

lines = []
lines.append('# UE LLM Toolkit — Tool Reference')
lines.append('')
lines.append(f'Auto-generated by \`ue-tool.sh generate-ref\` on {datetime.now().strftime(\"%Y-%m-%d %H:%M\")}.')
lines.append(f'Source: \`GET /mcp/tools\` ({len(tools)} tools)')
lines.append('')

# Quick-reference table
lines.append('## Quick Reference')
lines.append('')
lines.append('| Tool | Purpose |')
lines.append('|------|---------|')
for t in tools:
    name = t.get('name', '')
    desc = t.get('description', '').split('.')[0].split('\\n')[0][:80]
    lines.append(f'| \`{name}\` | {desc} |')
lines.append('')

# Detailed params
lines.append('## Tool Parameters')
lines.append('')
for t in tools:
    name = t.get('name', '')
    desc = t.get('description', 'No description')
    lines.append(f'### \`{name}\`')
    lines.append(f'{desc}')
    lines.append('')

    # Support both formats: plugin array or MCP inputSchema
    params_array = t.get('parameters', [])
    schema = t.get('inputSchema', t.get('input_schema', {}))
    props = schema.get('properties', {})
    schema_required = set(schema.get('required', []))

    params = []
    if params_array and isinstance(params_array, list):
        params = params_array
    elif props:
        for k, v in props.items():
            p = dict(v)
            p['name'] = k
            p['required'] = k in schema_required
            params.append(p)

    if not params:
        lines.append('No parameters.')
        lines.append('')
        continue

    req_params = [p for p in params if p.get('required')]
    opt_params = [p for p in params if not p.get('required')]

    if req_params:
        lines.append('**Required:**')
        for p in sorted(req_params, key=lambda x: x.get('name','')):
            pname = p.get('name', '?')
            ptype = p.get('type', '?')
            pdesc = p.get('description', '')
            enum = p.get('enum')
            if enum:
                pdesc += f\" [{', '.join(str(e) for e in enum)}]\"
            lines.append(f'- \`{pname}\` ({ptype}) — {pdesc}')
        lines.append('')

    if opt_params:
        lines.append('**Optional:**')
        for p in sorted(opt_params, key=lambda x: x.get('name','')):
            pname = p.get('name', '?')
            ptype = p.get('type', '?')
            pdesc = p.get('description', '')
            default = p.get('default')
            enum = p.get('enum')
            if enum:
                pdesc += f\" [{', '.join(str(e) for e in enum)}]\"
            if default is not None:
                pdesc += f' [default: {default}]'
            lines.append(f'- \`{pname}\` ({ptype}) — {pdesc}')
        lines.append('')

print('\\n'.join(lines))
" > "$output_file"

    echo "Generated: $output_file ($(wc -l < "$output_file") lines)"
}

# --- Main dispatch ---

case "${1:-}" in
    list)
        check_connectivity
        cmd_list
        ;;
    help)
        if [[ -z "${2:-}" ]]; then
            echo "Usage: ue-tool.sh help <tool_name>" >&2
            exit 1
        fi
        check_connectivity
        cmd_help "$2"
        ;;
    call)
        # Support: call [--raw] [--save path] <tool> '<json>'
        shift
        call_flags=()
        while [[ "${1:-}" == --* ]]; do
            case "$1" in
                --raw) call_flags+=(--raw); shift ;;
                --save) call_flags+=(--save "$2"); shift 2 ;;
                *) echo "Unknown flag: $1" >&2; exit 1 ;;
            esac
        done
        if [[ -z "${1:-}" ]]; then
            echo "Usage: ue-tool.sh call [--raw] [--save path] <tool_name> '<json>'" >&2
            exit 1
        fi
        cmd_call "${call_flags[@]+"${call_flags[@]}"}" "$1" "${2:-}"
        ;;
    generate-ref)
        cmd_generate_ref
        ;;
    save)
        cmd_save
        ;;
    close)
        cmd_close "${2:-}"
        ;;
    launch)
        cmd_launch
        ;;
    restart)
        cmd_restart "${2:-}"
        ;;
    status)
        cmd_status
        ;;
    *)
        echo "Usage: ue-tool.sh [--port PORT] {list|help|call|generate-ref|save|close [--force]|launch|restart [--force]|status}" >&2
        exit 1
        ;;
esac

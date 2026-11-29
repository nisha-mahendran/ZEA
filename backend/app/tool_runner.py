import json
from collections.abc import Callable
from dataclasses import dataclass

from psycopg import Connection

from app import code_tools
from app.code_tools import CodeScope, ToolError, default_scope
from app.event_store import insert_event
from app.models.event import EventCreate
from app.safe_paths import UnsafePath
from app.state_machine import get_current_phase
from app.states import Phase

MAX_ARGUMENT_CHARS = 2000

# Read-only code tools. Nothing here can write, deploy or open a PR.
READ_PHASES = frozenset(
    {Phase.INVESTIGATE, Phase.EXPERIMENT, Phase.DIAGNOSE, Phase.REMEDIATE}
)


@dataclass(frozen=True)
class Tool:
    function: Callable
    required: frozenset
    optional: frozenset
    phases: frozenset


TOOLS = {
    "list_files": Tool(
        code_tools.list_files, frozenset(), frozenset({"relative"}), READ_PHASES
    ),
    "read_file": Tool(
        code_tools.read_file,
        frozenset({"relative"}),
        frozenset({"start_line", "end_line"}),
        READ_PHASES,
    ),
    "search_code": Tool(
        code_tools.search_code,
        frozenset({"pattern"}),
        frozenset({"relative"}),
        READ_PHASES,
    ),
    "git_log": Tool(
        code_tools.git_log,
        frozenset({"relative"}),
        frozenset({"max_count"}),
        READ_PHASES,
    ),
    "git_show": Tool(
        code_tools.git_show,
        frozenset({"commit", "relative"}),
        frozenset(),
        READ_PHASES,
    ),
}


@dataclass
class ToolOutcome:
    ok: bool
    result: dict | None
    error: str | None
    event: dict


def _arguments_for_log(arguments) -> dict:
    # What goes into the event log. The arguments come from the model, so we
    # never store something huge or unreadable.
    try:
        text = json.dumps(arguments)
    except (TypeError, ValueError):
        return {"_omitted": "arguments were not valid JSON"}
    if len(text) > MAX_ARGUMENT_CHARS:
        return {"_omitted": f"arguments too large ({len(text)} characters)"}
    return arguments


def _check(name, arguments, phase: Phase) -> str | None:
    if not isinstance(name, str) or name not in TOOLS:
        return "Unknown tool"
    tool = TOOLS[name]
    if phase not in tool.phases:
        return f"Tool {name} is not allowed in phase {phase.value}"
    if not isinstance(arguments, dict) or not all(isinstance(k, str) for k in arguments):
        return "Arguments must be an object with text keys"
    logged = _arguments_for_log(arguments)
    if "_omitted" in logged and "_omitted" not in arguments:
        return "Arguments are too large or not valid JSON"
    unknown = set(arguments) - tool.required - tool.optional
    if unknown:
        return f"Unknown arguments: {', '.join(sorted(unknown))}"
    missing = tool.required - set(arguments)
    if missing:
        return f"Missing arguments: {', '.join(sorted(missing))}"
    return None


def run_tool(
    conn: Connection,
    incident_id: str,
    name: str,
    arguments: dict,
    scope: CodeScope | None = None,
) -> ToolOutcome:
    scope = scope or default_scope()
    phase = get_current_phase(conn, incident_id)

    error = _check(name, arguments, phase)
    result = None
    if error is None:
        try:
            result = TOOLS[name].function(scope, **arguments)
        except (ToolError, UnsafePath) as exc:
            error = str(exc)

    payload = {
        "name": name if isinstance(name, str) else "invalid",
        "arguments": _arguments_for_log(arguments),
        "phase": phase.value,
        "result": result,
    }
    if error:
        payload["error"] = error

    event = insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="zea",
            kind="tool_call",
            epistemic_status="observed",
            payload=payload,
            provenance={"source": "code_tools"},
        ),
    )
    return ToolOutcome(ok=error is None, result=result, error=error, event=event)
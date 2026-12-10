"""MCP server for reviewing completed Day 24 cases."""

import json
import re
from pathlib import Path
from threading import Lock
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
UI_PATH = Path(__file__).with_name("review.html")
REASON = re.compile(r"[A-Z][A-Z0-9_]{2,79}")
FLAG_LOCK = Lock()


def json_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def build_server(root: Path) -> MCPServer:
    server = MCPServer("case-review")
    outputs = root / "outputs"
    trace_path = root / "traces" / "trace.jsonl"
    flags_path = root / "review" / "flags.jsonl"

    def case_path(case_id: str) -> Path:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError("Invalid case ID")
        path = outputs / (case_id + ".json")
        if not path.is_file():
            raise ToolError("Case output is unavailable")
        return path

    @server.resource(UI_URI, mime_type="text/html;profile=mcp-app")
    def review_html() -> str:
        return UI_PATH.read_text(encoding="utf-8")

    @server.tool(meta={"ui": {"resourceUri": UI_URI}}, structured_output=True)
    def review_case(case_id: str) -> dict[str, Any]:
        """Review the assessment, timeline, refund, and provenance of a completed case."""
        output = json.loads(case_path(case_id).read_text(encoding="utf-8"))
        events = [event for event in json_lines(trace_path) if event.get("case_id") == case_id]
        refs = []
        for ref in output["evidence_refs"]:
            agents = sorted(
                {
                    event["actor"]
                    for event in events
                    if event["event_type"] == "tool_result_consumed"
                    and ref in event.get("evidence_refs", [])
                }
            )
            refs.append({"evidence_ref": ref, "agents": agents, "linked": bool(agents)})
        return {
            "case_id": case_id,
            "assessment": output["assessment"],
            "financial_resolution": output["financial_resolution"],
            "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
            "data_conflicts": output["data_conflicts"],
            "timeline": [
                {
                    key: event[key]
                    for key in ("actor", "event_type", "decision_code", "occurred_at")
                    if key in event
                }
                for event in events
            ],
            "evidence_refs": refs,
        }

    @server.tool(meta={"ui": {"visibility": ["app"]}}, structured_output=True)
    def flag_case(case_id: str, reason_code: str) -> dict[str, Any]:
        """Flag this output for human review."""
        case_path(case_id)
        if not REASON.fullmatch(reason_code):
            raise ToolError("Invalid reason code")
        flag = {"case_id": case_id, "reason_code": reason_code}
        with FLAG_LOCK:
            if flag in json_lines(flags_path):
                return {"created": False, **flag}
            flags_path.parent.mkdir(parents=True, exist_ok=True)
            with flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(flag) + "\n")
        return {"created": True, **flag}

    @server.tool(structured_output=True)
    def list_cases() -> dict[str, list[str]]:
        """List the completed case IDs."""
        return {
            "cases": sorted(
                path.stem for path in outputs.glob("*.json") if CASE_ID_PATTERN.fullmatch(path.stem)
            )
        }

    @server.tool(structured_output=True)
    def list_flagged() -> dict[str, list[dict[str, str]]]:
        """List the cases flagged by an operator."""
        with FLAG_LOCK:
            return {"flags": json_lines(flags_path)}

    return server


if __name__ == "__main__":
    build_server(Path.cwd()).run(transport="stdio")

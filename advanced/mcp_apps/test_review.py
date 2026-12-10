import asyncio
import json

from advanced.mcp_apps.server import UI_URI, build_server
from mcp import Client


def test_review_metadata_flags_and_provenance(tmp_path):
    output_path = tmp_path / "outputs" / "CASE_TEST.json"
    output_path.parent.mkdir()
    output = {
        "assessment": {"primary_issue": "duplicate_charge", "confidence": 0.98},
        "financial_resolution": {"recommended_refund_brl": 12, "refund_lines": []},
        "root_cause_analysis": {"responsible_parties": []},
        "data_conflicts": [],
        "evidence_refs": ["ev_demo_linked", "ev_demo_unlinked"],
    }
    output_path.write_text(json.dumps(output), encoding="utf-8")
    trace_path = tmp_path / "traces" / "trace.jsonl"
    trace_path.parent.mkdir()
    trace_path.write_text(
        json.dumps(
            {
                "case_id": "CASE_TEST",
                "event_type": "tool_result_consumed",
                "actor": "payment-agent",
                "evidence_refs": ["ev_demo_linked"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    async def exercise():
        async with Client(build_server(tmp_path)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            html = (await client.read_resource(UI_URI)).contents[0]
            assert html.mime_type == "text/html;profile=mcp-app"
            assert "Investigation timeline" in html.text
            assert (await client.call_tool("list_cases", {})).structured_content == {
                "cases": ["CASE_TEST"]
            }
            result = await client.call_tool("review_case", {"case_id": "CASE_TEST"})
            assert result.content[0].text
            assert result.structured_content["evidence_refs"] == [
                {"evidence_ref": "ev_demo_linked", "agents": ["payment-agent"], "linked": True},
                {"evidence_ref": "ev_demo_unlinked", "agents": [], "linked": False},
            ]
            traversal = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert traversal.is_error
            invalid = await client.call_tool(
                "flag_case", {"case_id": "CASE_TEST", "reason_code": "bad code"}
            )
            assert invalid.is_error
            flag = {"case_id": "CASE_TEST", "reason_code": "NEEDS_REVIEW"}
            first = await client.call_tool("flag_case", flag)
            again = await client.call_tool("flag_case", flag)
            assert first.structured_content["created"] is True
            assert again.structured_content["created"] is False
            result = await client.call_tool("list_flagged", {})
            assert result.structured_content == {"flags": [flag]}

    asyncio.run(exercise())
    assert len((tmp_path / "review" / "flags.jsonl").read_text().splitlines()) == 1
    assert json.loads(output_path.read_text()) == output

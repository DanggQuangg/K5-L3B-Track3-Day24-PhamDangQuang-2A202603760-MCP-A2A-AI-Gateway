import asyncio
import json
import shutil
from collections import Counter, OrderedDict, defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

from advanced.ag_ui.server import stream_events
from ag_ui import core
from ag_ui.encoder import EventEncoder
from mcp import Client

from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import TABLES, WORLD_VERSION, World

CASE_ID = "CASE_TEST_001"


def prepare_inputs(root):
    (root / "inputs").mkdir()
    case_ids = [CASE_ID, *(f"CASE_{i:03}" for i in range(2, 101))]
    (root / "case-set.json").write_text(
        json.dumps(
            {
                "variant_id": "l3a",
                "case_set_version": "test-v1",
                "case_ids": case_ids,
            }
        ),
        encoding="utf-8",
    )
    for case_id in case_ids:
        (root / "inputs" / f"{case_id}.json").write_text(
            json.dumps(
                {
                    "case_id": case_id,
                    "referenced_order_ids": ["order1"],
                    "customer_message": "My order was canceled, but I paid.",
                }
            ),
            encoding="utf-8",
        )
    shutil.copytree(Path(__file__).resolve().parents[2] / "contracts", root / "contracts")


@asynccontextmanager
async def in_process_gateway(endpoint, key, contracts):
    data = {table: {} for table in TABLES}
    data["world_version"] = WORLD_VERSION
    data["case_scopes"][CASE_ID] = {"order_ids": ["order1"]}
    data["orders"]["order1"] = {"order_id": "order1", "order_status": "canceled"}
    data["payments"]["order1"] = [
        {
            "payment_reference": "test_payment",
            "payment_value": 12.34,
            "status": "captured",
        }
    ]
    data["policies"]["refund"] = {
        "canceled_or_unavailable_after_payment": "Refund the full amount captured for the order.",
        "refund_line_entity": "order_id",
    }
    async with Client(build_server(EvidenceService(World(data), None))) as client:

        class Gateway:
            async def call(self, tool, **arguments):
                result = await client.call_tool(tool, arguments)
                assert not result.is_error
                contracts.validate_evidence(result.structured_content, "test evidence")
                return result.structured_content

        yield Gateway()


def test_stream_order_state_and_follow_up(tmp_path, monkeypatch):
    prepare_inputs(tmp_path)
    monkeypatch.setenv("MCP_API_KEY", "sk-team-agui_test_key_example")
    monkeypatch.setenv("MCP_ENDPOINT", "http://localhost:8001/mcp")
    threads = OrderedDict()

    async def collect(payload, **kwargs):
        encoder = EventEncoder()
        return [
            json.loads(encoder.encode(event).split("data: ", 1)[1])
            async for event in stream_events(
                payload, root=tmp_path, threads=threads, connector=in_process_gateway, **kwargs
            )
        ]

    async def exercise():
        investigation = core.RunAgentInput(
            thread_id="test", run_id="investigate", messages=[], state={"case_id": CASE_ID}
        )
        events = await collect(investigation)
        assert events[0]["type"] == "RUN_STARTED"
        assert events[-1]["type"] == "RUN_FINISHED"
        assert not any(event["type"] == "RUN_ERROR" for event in events)
        state = {}
        tools = defaultdict(list)
        text = defaultdict(list)
        steps = Counter()
        for event in events:
            event_type = event["type"]
            if event_type == "STATE_SNAPSHOT":
                state = event["snapshot"]
            if event_type == "STATE_DELTA":
                for patch in event["delta"]:
                    if patch["op"] == "add":
                        assert patch["path"] == "/timeline/-"
                        state["timeline"].append(patch["value"])
                    else:
                        assert patch["op"] == "replace"
                        state[patch["path"][1:]] = patch["value"]
            if event_type.startswith("TOOL_CALL_"):
                tools[event["toolCallId"]].append(event_type)
            if event_type.startswith("TEXT_MESSAGE_"):
                text[event["messageId"]].append(event_type)
            if event_type == "STEP_STARTED":
                steps[event["stepName"]] += 1
            if event_type == "STEP_FINISHED":
                assert steps[event["stepName"]] == 1
                steps[event["stepName"]] -= 1
        assert len(tools) == 3
        assert all(
            order
            == [
                "TOOL_CALL_START",
                "TOOL_CALL_ARGS",
                "TOOL_CALL_END",
                "TOOL_CALL_RESULT",
            ]
            for order in tools.values()
        )
        assert list(text.values()) == [
            [
                "TEXT_MESSAGE_START",
                "TEXT_MESSAGE_CONTENT",
                "TEXT_MESSAGE_END",
            ]
        ]
        assert steps and not any(steps.values())
        assert state["status"] == "done"
        assert state["output"]["case_id"] == CASE_ID
        assert {event["event_type"] for event in state["timeline"]} >= {
            "case_received",
            "task_assigned",
            "tool_result_consumed",
            "handoff",
            "verification_completed",
            "case_finalized",
        }
        follow_up = core.RunAgentInput(
            thread_id="test",
            run_id="follow-up",
            messages=[{"role": "user", "id": "question", "content": "How much is the refund?"}],
        )
        answer = await collect(follow_up)
        assert [event["type"] for event in answer] == [
            "RUN_STARTED",
            "TEXT_MESSAGE_START",
            "TEXT_MESSAGE_CONTENT",
            "TEXT_MESSAGE_END",
            "RUN_FINISHED",
        ]
        assert answer[2]["delta"] == "Recommended refund: BRL 12.34."

        async def broken_solver(*args):
            raise NotImplementedError

        failed = await collect(investigation, solver=broken_solver)
        assert failed[0]["type"] == "RUN_STARTED"
        assert failed[-1]["type"] == "RUN_ERROR"
        assert failed[-1]["code"] == "NO_SOLVER"
        assert not any(event["type"] == "RUN_FINISHED" for event in failed)

    asyncio.run(exercise())

"""Stream a Day 24 investigation and evidence-backed follow-up chat over AG-UI."""

import asyncio
import contextlib
import json
import logging
from collections import OrderedDict
from pathlib import Path
from uuid import uuid4

from ag_ui import core
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

LOG = logging.getLogger(__name__)
MAX_THREADS = 128


class ObservingGateway:
    def __init__(self, inner, send):
        self.inner = inner
        self.send = send

    async def call(self, tool_name, *, case_id, **args):
        return await self.observe("call", tool_name, case_id, args)

    async def try_call(self, tool_name, *, case_id, **args):
        return await self.observe("try_call", tool_name, case_id, args)

    async def observe(self, method, tool_name, case_id, args):
        call_id = uuid4().hex
        before = self.inner.stats.retries
        self.send(core.ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self.send(
            core.ToolCallArgsEvent(
                tool_call_id=call_id, delta=json.dumps({"case_id": case_id, **args})
            )
        )
        summary = {"found": False}
        try:
            result = await getattr(self.inner, method)(tool_name, case_id=case_id, **args)
            evidence = result if method == "call" else result.evidence
            if evidence:
                summary = {
                    "evidence_ref": evidence["evidence_ref"],
                    "domain": evidence["domain"],
                    "found": evidence["data"].get("found", True),
                }
            return result
        finally:
            self.send(core.ToolCallEndEvent(tool_call_id=call_id))
            self.send(
                core.ToolCallResultEvent(
                    message_id=uuid4().hex,
                    tool_call_id=call_id,
                    content=json.dumps(summary),
                    metadata={"retries": self.inner.stats.retries - before},
                )
            )


class ObservingTrace:
    def __init__(self, inner, send):
        self.inner = inner
        self.contracts = inner.contracts
        self.send = send
        self.steps = {}
        self.step_number = 0

    def emit(self, **fields):
        event = self.inner.emit(**fields)
        event_type = event["event_type"]
        if event_type == "task_assigned":
            self.step_number += 1
            name = f"{self.step_number} · {event['target']} · {event['decision_code']}"
            self.steps[event["target"]] = name
            self.send(core.StepStartedEvent(step_name=name))
        self.send(
            core.StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": event}])
        )
        if event_type in {"handoff", "verification_completed"}:
            name = self.steps.pop(event["actor"], None)
            if name:
                self.send(core.StepFinishedEvent(step_name=name))
        return event


def format_answer(output, question=""):
    assessment = output["assessment"]
    responsible = output["root_cause_analysis"]["responsible_parties"]
    parties = ", ".join(
        row["party_type"].replace("_", " ") + (f" ({row['party_id']})" if row["party_id"] else "")
        for row in responsible
    )
    summary = (
        f"{output['case_id']}: {assessment['primary_issue'].replace('_', ' ')} "
        f"({assessment['confidence']:.0%} confidence)."
    )
    total = output["financial_resolution"]["recommended_refund_brl"]
    refund = f"Recommended refund: BRL {total:.2f}."
    question = question.casefold()
    if any(word in question for word in ("evidence", "proof", "bằng chứng", "chứng cứ")):
        refs = ", ".join(output["evidence_refs"])
        return f"Cited evidence: {refs}." if refs else "The case output contains no evidence refs."
    if any(word in question for word in ("responsib", "who", "trách nhiệm", "bên nào")):
        return f"Responsible parties: {parties}."
    if any(word in question for word in ("refund", "amount", "hoàn", "bao nhiêu")):
        return refund
    return f"{summary} {refund} Responsible parties: {parties}."


def emit_message(send, text):
    message_id = uuid4().hex
    send(core.TextMessageStartEvent(message_id=message_id, role="assistant"))
    send(core.TextMessageContentEvent(message_id=message_id, delta=text))
    send(core.TextMessageEndEvent(message_id=message_id))


async def stream_events(payload, *, root, threads, solver=solve_case, connector=connect_gateway):
    events = asyncio.Queue()
    send = events.put_nowait

    async def run():
        send(core.RunStartedEvent(thread_id=payload.thread_id, run_id=payload.run_id))
        try:
            state = payload.state if isinstance(payload.state, dict) else {}
            case_id = state.get("case_id")
            if case_id:
                if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
                    send(core.RunErrorEvent(message="Invalid case ID.", code="INVALID_CASE_ID"))
                    return
                cases = load_case_set(root).cases
                if case_id not in cases:
                    send(core.RunErrorEvent(message="Case ID was not found.", code="UNKNOWN_CASE"))
                    return
                send(
                    core.StateSnapshotEvent(
                        snapshot={
                            "status": "investigating",
                            "timeline": [],
                            "output": None,
                        }
                    )
                )
                settings = Settings.load(root)
                contracts = Contracts(root / "contracts" / "schemas")
                trace = ObservingTrace(
                    TraceWriter(root / "traces" / "agui" / f"{uuid4().hex}.jsonl", contracts), send
                )
                trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                async with connector(
                    settings.mcp_endpoint, settings.team_api_key, contracts
                ) as raw:
                    gateway = ObservingGateway(ResilientGateway(raw), send)
                    try:
                        output = await solver(cases[case_id], gateway, trace)
                    except NotImplementedError:
                        send(
                            core.RunErrorEvent(
                                message="The case solver is unimplemented.", code="NO_SOLVER"
                            )
                        )
                        return
                    except GatewayError as error:
                        reason = f"TOOL_{error.kind}"
                        output = insufficient_evidence_output(case_id, reason=reason)
                        emit_fallback_trace(trace, case_id, reason)
                contracts.validate_output(output, "AG-UI case output")
                trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                threads[payload.thread_id] = output
                threads.move_to_end(payload.thread_id)
                if len(threads) > MAX_THREADS:
                    threads.popitem(last=False)
                send(
                    core.StateDeltaEvent(
                        delta=[
                            {"op": "replace", "path": "/output", "value": output},
                            {"op": "replace", "path": "/status", "value": "done"},
                        ]
                    )
                )
                emit_message(send, format_answer(output))
            else:
                output = threads.get(payload.thread_id)
                question = next(
                    (
                        message.content
                        for message in reversed(payload.messages)
                        if message.role == "user" and isinstance(message.content, str)
                    ),
                    "",
                )
                if not output or not question.strip():
                    send(
                        core.RunErrorEvent(
                            message="Investigate a case before sending a follow-up question.",
                            code="MISSING_CASE_OR_QUESTION",
                        )
                    )
                    return
                threads.move_to_end(payload.thread_id)
                emit_message(send, format_answer(output, question))
            send(core.RunFinishedEvent(thread_id=payload.thread_id, run_id=payload.run_id))
        except Exception:
            LOG.exception("Day 24 investigation failed")
            send(
                core.RunErrorEvent(
                    message="Investigation failed. Check the local server and solver logs.",
                    code="INVESTIGATION_FAILED",
                )
            )
        finally:
            send(None)

    task = asyncio.create_task(run())
    try:
        while (event := await events.get()) is not None:
            yield event
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def build_app(root: Path) -> Starlette:
    threads = OrderedDict()

    async def index(request: Request) -> FileResponse:
        return FileResponse(Path(__file__).with_name("index.html"))

    async def run(request: Request):
        try:
            payload = core.RunAgentInput.model_validate(await request.json())
        except ValueError:
            return JSONResponse({"error": "Invalid AG-UI run request"}, status_code=400)
        if not (1 <= len(payload.thread_id) <= 128 and 1 <= len(payload.run_id) <= 128):
            return JSONResponse({"error": "Invalid thread or run ID"}, status_code=400)

        async def sse():
            encoder = EventEncoder()
            async with contextlib.aclosing(
                stream_events(payload, root=root, threads=threads)
            ) as events:
                async for event in events:
                    yield encoder.encode(event)

        return StreamingResponse(
            sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return Starlette(routes=[Route("/", index), Route("/run", run, methods=["POST"])])


app = build_app(Path.cwd())

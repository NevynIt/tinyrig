import asyncio
import os
import shutil
from dataclasses import replace

import pytest

from test_engine_resources import ROOT, Clock, Runtime, project
from tinyrig.codex import CodexRuntime
from tinyrig.config import LocalInference, load
from tinyrig.engine import Engine
from tinyrig.operations import native_tools


def send(engine, recipient, body):
    return engine.dispatch("message.send", {"recipient": recipient, "body": body})


async def call(engine, actor, tool, **args):
    seat = engine.seat_status(actor)
    return await engine.tool(seat["thread"], tool, args, seat["active_turn"])


def test_seat_priority_applies_when_a_turn_slot_frees(tmp_path):
    async def verify():
        factory = project()
        factory = replace(factory, budget=replace(factory.budget, max_concurrent=1))
        engine = Engine(factory, tmp_path / "queue.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            for name in ("builder", "project_manager", "architect", "strategist"):
                await send(engine, name, name)
            expected = ["strategist", "architect", "project_manager", "builder"]
            for name in expected:
                await engine.step()
                seat, thread, turn, _, _ = runtime.turns[-1]
                assert seat == name
                await runtime.complete(thread, turn)
            assert [entry[0] for entry in runtime.turns] == expected
        finally:
            await engine.close()

    asyncio.run(verify())


def test_local_turns_continue_with_cloud_paused_and_have_their_own_cap(tmp_path):
    async def verify():
        factory = project()
        names = ("builder", "formatter", "normalizer", "architect")
        seats = factory.seats | {name: replace(factory.seats[name], local=True) for name in names}
        factory = replace(factory, seats=seats, local_inference=LocalInference("http://127.0.0.1:9000/v1", 4, 32768))
        engine = Engine(factory, tmp_path / "queue.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await engine.dispatch("budget.pause", {})
            cloud = await engine.dispatch("inbox.send", {"body": "Cloud can wait."})
            for name in names:
                await send(engine, name, "Review the evidence.")
            await engine.step()
            assert engine.seat_status("strategist")["state"] == "budget-paused"
            assert engine.occupied_turn_slots(False) == 0
            assert engine.occupied_turn_slots(True) == 4
            assert {turn[0] for turn in runtime.turns} == set(names)
            assert engine.store.message(cloud["id"])["state"] == "queued"
            assert not any(row["turns_per_minute"] for row in engine.store.budget_history())
            followup = await send(engine, "builder", "Keep reviewing while cloud is paused.")
            current = next(turn for turn in runtime.turns if turn[0] == "builder")
            await runtime.complete(current[1], current[2])
            await engine.step()
            assert engine.store.message(followup["id"])["state"] == "delivered"
            assert engine.occupied_turn_slots(True) == 4
            assert engine.store.message(cloud["id"])["state"] == "queued"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_warm_seat_gets_ordinary_slot_before_cold_seat(tmp_path):
    async def verify():
        factory = project()
        factory = replace(factory, budget=replace(factory.budget, max_concurrent=1, prefer_warm_seats=True))
        clock = Clock()
        engine = Engine(factory, tmp_path / "queue.db", clock)
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await send(engine, "builder", "First build")
            await engine.step()
            _, thread, turn, *_ = runtime.turns[-1]
            await runtime.complete(thread, turn)
            await engine.step()
            assert engine.warm_seats() == {"builder"}

            await send(engine, "architect", "Cold work")
            await send(engine, "builder", "Follow-up build")
            await engine.dispatch("inbox.send", {"body": "Operator question"})
            for expected in ("strategist", "builder", "architect"):
                await engine.step()
                seat, thread, turn, *_ = runtime.turns[-1]
                assert seat == expected
                await runtime.complete(thread, turn)
            clock.now += 46 * 60
            assert not engine.warm_seats()
        finally:
            await engine.close()

    asyncio.run(verify())


def test_operator_and_strategist_routes_lead_when_pacing_allows_delivery(tmp_path):
    async def verify():
        factory = project()
        factory = replace(factory, budget=replace(factory.budget, max_concurrent=1))
        engine = Engine(factory, tmp_path / "queue.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            active = await send(engine, "formatter", "Already working")
            await engine.step()
            with engine.db:
                builder = engine.store.enqueue("project_manager", "builder", "Forced team work")
                peer = engine.store.enqueue("architect", "strategist", "Promoted peer note")
                pm_peer = engine.store.enqueue("builder", "project_manager", "Promoted note to PM")
                strategist = engine.store.enqueue("strategist", "project_manager", "Strategist guidance")
                followup = engine.store.enqueue("strategist", "project_manager", "Strategist follow-up")
            first = await engine.dispatch("inbox.send", {"body": "Operator question"})
            second = await engine.dispatch("inbox.send", {"body": "Operator follow-up"})
            await engine.dispatch("queue.reorder", {"ids": [peer["id"], pm_peer["id"], followup["id"], second["id"]]})
            page = await engine.dispatch("inbox.queue", {})
            expected = [first, second, strategist, followup, peer, pm_peer, builder]
            assert [row["id"] for row in page["queued"]] == [row["id"] for row in expected]

            await engine.step()
            assert len(runtime.turns) == 1
            assert engine.store.message(active["id"])["state"] == "delivered"
            await engine.dispatch("budget.dial", {"speed": 0})
            _, thread, turn, _, _ = runtime.turns[-1]
            await runtime.complete(thread, turn)
            await engine.step()
            assert len(runtime.turns) == 1
            await engine.dispatch("budget.resume", {})
            await engine.dispatch("queue.force", {"id": builder["id"]})
            expected = [first, second, strategist, followup, builder, peer, pm_peer]
            page = await engine.dispatch("inbox.queue", {})
            assert [row["id"] for row in page["queued"]] == [row["id"] for row in expected]

            for batch in ((first, second, peer), (strategist, followup, pm_peer), (builder,)):
                await engine.step()
                _, thread, turn, text, _ = runtime.turns[-1]
                offsets = [text.index(f"TinyRig message {message['id']} ") for message in batch]
                assert offsets == sorted(offsets)
                for message in batch:
                    receipt = engine.store.message(message["id"])
                    assert (receipt["state"], receipt["thread"], receipt["turn"]) == ("delivered", thread, turn)
                await runtime.complete(thread, turn)
                await engine.step()
                assert all(engine.store.message(message["id"])["state"] == "processed" for message in batch)
            assert len(runtime.turns) == 4
        finally:
            await engine.close()

    asyncio.run(verify())


def test_one_turn_delivers_a_snapshot_and_keeps_each_receipt(tmp_path):
    async def verify():
        engine = Engine(project(), tmp_path / "snapshot.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            first = await send(engine, "formatter", "First observation")
            with engine.db:
                peer = engine.store.enqueue("architect", "formatter", "Peer update")
            second = await send(engine, "formatter", "Second observation")
            await engine.dispatch("queue.reorder", {"ids": [second["id"]]})
            await engine.step()
            _, thread, turn, text, _ = runtime.turns[-1]
            assert text.index("First observation") < text.index("Second observation") < text.index("Peer update")
            assert text.count("Current standing authorizations") == 1
            active = (await engine.dispatch("queue.list", {"seat": "formatter"}))["active_deliveries"]
            assert {row["id"] for row in active} == {first["id"], second["id"], peer["id"]}
            assert {row["turn"] for row in active} == {turn}
            later = await send(engine, "formatter", "Arrived during the turn")
            await engine.step()
            assert len(runtime.turns) == 1
            assert engine.store.message(later["id"])["state"] == "queued"
            await runtime.complete(thread, turn, status="failed")
            await engine.step()
            assert all(engine.store.message(row["id"])["state"] == "failed" for row in active)
            assert "Arrived during the turn" in runtime.turns[-1][3]
            assert engine.store.message(later["id"])["turn"] != turn
        finally:
            await engine.close()

    asyncio.run(verify())


def test_combined_contact_keeps_operator_priority_and_coordinator_queue_controls(tmp_path):
    async def verify():
        example = ROOT / "examples/architecture-planning"
        factory = load(example / "factory.toml", example / "project.toml")
        engine = Engine(factory, tmp_path / "queue.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            await send(engine, "reviewer", "Review an existing draft.")
            await engine.step()
            reviewer_turn = runtime.turns[-1][2]
            first = await send(engine, "reviewer", "Earlier evidence.")
            second = await send(engine, "reviewer", "New urgent evidence.")
            obsolete = engine.send("researcher", {"recipient": "reviewer", "body": "Superseded evidence."})
            await engine.dispatch("queue.reorder", {"ids": [obsolete["id"]]})
            operator = await engine.dispatch("inbox.send", {"body": "Check the review queue."})
            page = await engine.dispatch("inbox.queue", {})
            assert page["queued"][0]["id"] == operator["id"]
            await engine.step()
            assert runtime.turns[-1][0] == "architect"

            page = await call(engine, "architect", "list_queued_messages", seat="reviewer")
            assert page["active_deliveries"][0]["turn"] == reviewer_turn
            with pytest.raises(ValueError, match="unavailable"):
                await call(engine, "reviewer", "list_queued_messages", seat="architect")
            await call(engine, "architect", "cancel_queued_message", id=obsolete["id"], reason="Superseded")
            order = await call(engine, "architect", "reorder_queue", ids=[second["id"]])
            assert order["order"] == [first["id"], second["id"]]
            result = await call(engine, "architect", "interrupt_for_message", id=second["id"])
            assert result["interrupt_requested"] and result["seat"] == "reviewer"
            assert result["next_for_recipient"] == first["id"]
            await engine.step()
            seat, _, turn, text, _ = runtime.turns[-1]
            assert seat == "reviewer" and turn != reviewer_turn
            assert text.index("Earlier evidence.") < text.index("New urgent evidence.")
            assert "Superseded evidence." not in text
            assert engine.store.message(obsolete["id"])["state"] == "cancelled"
        finally:
            await engine.close()

    asyncio.run(verify())


def test_queue_access_cancellation_and_sender_order_survive_restart(tmp_path):
    async def verify():
        factory = project()
        db = tmp_path / "queue.db"
        engine = Engine(factory, db, Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            tools = {seat: {tool["name"] for tool in native_tools(factory.seats[seat])}
                     for seat in ("strategist", "project_manager", "builder")}
            assert "list_queued_messages" in tools["strategist"]
            assert "cancel_queued_message" not in tools["strategist"]
            assert {"list_queued_messages", "cancel_queued_message", "reorder_queue",
                    "interrupt_for_message"} <= tools["project_manager"]
            assert {"list_queued_messages", "cancel_queued_message", "reorder_queue",
                    "interrupt_for_message"}.isdisjoint(tools["builder"])
            for name in tools:
                await send(engine, name, "Look at the queue.")
            await engine.step()
            with engine.db:
                first = engine.store.enqueue("architect", "formatter", "First")
                other = engine.store.enqueue("normalizer", "formatter", "Other route")
                second = engine.store.enqueue("architect", "formatter", "Second")
            with pytest.raises(ValueError, match="unavailable"):
                await call(engine, "builder", "list_queued_messages", seat="formatter")
            with pytest.raises(ValueError, match="unavailable"):
                await call(engine, "strategist", "cancel_queued_message", id=other["id"], reason="Superseded")
            with pytest.raises(ValueError, match="distinct"):
                await call(engine, "project_manager", "reorder_queue", ids=[second["id"], second["id"]])
            with pytest.raises(ValueError, match="waiting delivery"):
                await call(engine, "project_manager", "cancel_queued_message", id=1, reason="Already in flight")

            order = await call(engine, "project_manager", "reorder_queue", ids=[second["id"], other["id"]])
            assert order["order"] == [first["id"], second["id"], other["id"]]
            view = await call(engine, "strategist", "list_queued_messages", seat="formatter", limit=1)
            assert view["next_offset"] == 1 and view["queued"][0]["body"] == "First"
            second_page = await call(engine, "project_manager", "list_queued_messages", seat="formatter", offset=1)
            assert [entry["id"] for entry in second_page["queued"]] == [second["id"], other["id"]]
            await call(engine, "project_manager", "cancel_queued_message", id=other["id"], reason="Superseded")
            receipt = engine.store.message(other["id"])
            assert receipt["state"] == "cancelled" and receipt["body"] == "Other route"
            assert "project_manager: Superseded" in receipt["error"]
        finally:
            await engine.close()

        restarted = Engine(factory, db, Clock())
        try:
            queue = await restarted.dispatch("queue.list", {"seat": "formatter"})
            assert [entry["id"] for entry in queue["queued"]] == [first["id"], second["id"]]
            assert restarted.store.message(other["id"])["state"] == "cancelled"
        finally:
            await restarted.close()

    asyncio.run(verify())


@pytest.mark.parametrize("recipient", ["formatter", "architect"])
def test_pm_can_interrupt_a_turn_for_urgent_messages_within_pacing(tmp_path, recipient):
    async def verify():
        factory = project()
        factory = replace(factory, budget=replace(factory.budget, max_concurrent=2))
        engine = Engine(factory, tmp_path / "queue.db", Clock())
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            working = await send(engine, "formatter", "Work in progress")
            await send(engine, "project_manager", "Handle urgent news.")
            await engine.step()
            with engine.db:
                first = engine.store.enqueue("normalizer", recipient, "Earlier on the same route")
                second = engine.store.enqueue("normalizer", recipient, "Urgent")
                unrelated = engine.store.enqueue("architect", "strategist", "A later question")
            await engine.dispatch("budget.pause", {})
            with pytest.raises(ValueError, match="waiting on budget"):
                await call(engine, "project_manager", "interrupt_for_message", id=second["id"], seat="formatter")
            assert engine.seat_status("formatter")["active_turn"]
            await engine.dispatch("budget.resume", {})
            args = {"seat": "formatter"} if recipient != "formatter" else {}
            result = await call(engine, "project_manager", "interrupt_for_message", id=second["id"], **args)
            assert result["interrupt_requested"] and result["next_for_recipient"] == first["id"]
            await engine.step()
            assert engine.store.message(working["id"])["state"] == "failed"
            assert f"prioritize message {second['id']}" in engine.store.message(working["id"])["error"]
            first_delivery, urgent = (engine.store.message(message["id"]) for message in (first, second))
            assert first_delivery["state"] == urgent["state"] == "delivered"
            assert first_delivery["turn"] == urgent["turn"]
            text = runtime.turns[-1][3]
            assert text.index("Earlier on the same route") < text.index("Urgent")
            assert engine.store.message(unrelated["id"])["state"] == "queued"
            seat = engine.seat_status(recipient)
            await runtime.complete(seat["thread"], seat["active_turn"])
            await engine.step()
            assert engine.store.message(second["id"])["state"] == "processed"
        finally:
            await engine.close()

    asyncio.run(verify())


@pytest.mark.skipif(
    not os.environ.get("TINYRIG_NATIVE_PROBE") or shutil.which("codex") is None,
    reason="set TINYRIG_NATIVE_PROBE=1 to run the installed Codex against a local test provider",
)
def test_native_project_manager_can_read_a_seats_queue(tmp_path, native_provider, monkeypatch):
    native_provider.requires_openai_auth = True
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    called = False

    def reply(_):
        nonlocal called
        tools = {item.get("name") for item in native_provider.captures[-1].get("tools", [])}
        if called or "list_queued_messages" not in tools:
            return None
        called = True
        return {
            "id": "function_1", "type": "function_call", "name": "list_queued_messages",
            "call_id": "read_queue", "arguments": '{"seat":"formatter"}', "status": "completed",
        }

    native_provider.response_item = reply

    async def verify():
        factory = project()
        pm = factory.seats["project_manager"]
        factory = replace(factory, budget=replace(factory.budget, max_concurrent=1),
                          seats=factory.seats | {pm.name: replace(pm, model="gpt-5.3-codex")})
        engine = Engine(factory, tmp_path / "queue.db", Clock())
        completed = asyncio.Event()

        def event(method, params):
            engine.emit(method, params)
            if method == "turn/completed":
                completed.set()

        runtime = CodexRuntime(tmp_path / "codex", tmp_path / "seats", factory.seats, event, engine.tool)
        runtime.home.mkdir(mode=0o700)
        (runtime.home / "auth.json").write_text('{"auth_mode":"apikey","OPENAI_API_KEY":"tinyrig-local-test-key"}')
        await engine.open(runtime)
        try:
            await send(engine, "formatter", "Formatter queue canary.")
            first = await send(engine, "project_manager", "Inspect the formatter queue.")
            second = await send(engine, "project_manager", "Include the oldest receipt.")
            await engine.step()
            await asyncio.wait_for(completed.wait(), 10)
            assert any("Inspect the formatter queue." in str(request.get("input"))
                       and "Include the oldest receipt." in str(request.get("input"))
                       for request in native_provider.captures)
            await engine.step()
            both = [engine.store.message(message["id"]) for message in (first, second)]
            assert all(row["state"] == "processed" for row in both) and both[0]["turn"] == both[1]["turn"]
            assert called, [(list(payload), [(item.get("type"), item.get("name")) for item in payload.get("tools", [])])
                            for payload in native_provider.captures]
            provider_tools = [{item.get("name") for item in payload.get("tools", [])}
                              for payload in native_provider.captures]
            assert any({"list_queued_messages", "interrupt_for_message"} <= tools for tools in provider_tools)
            result = next(item for payload in native_provider.captures for item in payload.get("input", [])
                          if isinstance(item, dict) and item.get("call_id") == "read_queue"
                          and item["type"] == "function_call_output")
            assert "Formatter queue canary." in str(result["output"])
        finally:
            await engine.close()

    asyncio.run(verify())


def test_operator_can_force_one_delivery_through_a_provider_limit_without_overtaking(tmp_path):
    async def verify():
        clock = Clock()
        engine = Engine(project(), tmp_path / "force.db", clock)
        runtime = Runtime(engine)
        await engine.open(runtime)
        try:
            first = await send(engine, "project_manager", "First PM request")
            later = await send(engine, "project_manager", "Later PM request")
            with engine.db:
                priority = engine.store.enqueue("strategist", "project_manager", "Wait for allowance")
            peer = await engine.dispatch("inbox.send", {"body": "Stay in the regular queue."})
            allowance = await runtime.limits()
            allowance["rateLimits"]["primary"]["usedPercent"] = 100
            engine.emit("account/rateLimits/updated", allowance | {"ordinaryUsageAllowed": False})
            await engine.step()
            assert engine.budget()["hard_limit"] and not runtime.turns

            with pytest.raises(ValueError, match=f"#{first['id']} goes first"):
                await engine.dispatch("queue.force", {"id": later["id"]})
            with pytest.raises(ValueError, match="Only the operator"):
                await engine.handle("queue.force", {"id": first["id"]}, "project_manager")
            request = await engine.dispatch("queue.force", {"id": first["id"]})
            assert request == {"id": first["id"], "state": "queued"}
            snapshot = await engine.dispatch("inbox.queue", {})
            head = snapshot["queued"][0]
            assert head["id"] == first["id"] and head["forced_at"] == clock.now
            later_entry = next(row for row in snapshot["queued"] if row["id"] == later["id"])
            assert later_entry["earlier_id"] == first["id"]

            await engine.step()
            assert [entry[0] for entry in runtime.turns] == ["project_manager"]
            assert engine.store.message(first["id"])["state"] == "delivered"
            assert engine.store.message(later["id"])["state"] == "queued"
            assert engine.store.message(peer["id"])["state"] == "queued"
            assert engine.store.message(priority["id"])["state"] == "queued"

            _, thread, turn, _, _ = runtime.turns[-1]
            engine.emit("turn/completed", {"threadId": thread, "turn": {
                "id": turn, "status": "failed", "error": {"message": "Provider account limit"},
            }})
            await engine.step()
            receipt = (await engine.dispatch("inbox.queue", {"receipt": first["id"]}))["receipt"]
            assert receipt == {"id": first["id"], "state": "failed", "error": "Provider account limit"}
            assert len(runtime.turns) == 1
        finally:
            await engine.close()

    asyncio.run(verify())

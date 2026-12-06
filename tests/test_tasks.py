import sqlite3
from types import SimpleNamespace

import pytest

from tinyrig.tasks import TaskBoard


@pytest.fixture
def rig(tmp_path):
    db = sqlite3.connect(tmp_path / "project.db")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("CREATE TABLE queued (sender, recipient, body, task, kind)")
    code = tmp_path / "modules" / "encoder"
    code.mkdir(parents=True)
    config = {
        "manager": "manager",
        "repository": tmp_path,
        "seats": {
            "manager": SimpleNamespace(write=()),
            "strategist": SimpleNamespace(write=()),
            "encoder": SimpleNamespace(write=(code,)),
            "testing": SimpleNamespace(write=(tmp_path / "tests",)),
        },
        "now": lambda: 10,
    }

    def enqueue(sender, recipient, body, task_id=None, kind="message"):
        db.execute("INSERT INTO queued VALUES (?, ?, ?, ?, ?)", (sender, recipient, body, task_id, kind))

    board = TaskBoard(db, **config, enqueue=enqueue)
    yield SimpleNamespace(db=db, board=board, config=config, enqueue=enqueue, path=tmp_path)
    db.close()


def create(board, objective, **fields):
    return board.handle("task.create", {
        "objective": objective,
        "title": "Encode a line",
        "description": "Encode the supported alphabets",
        "criteria": "Round-trip examples pass",
    } | fields, "manager")


def authorize(board):
    return board.handle("objective.create", {"body": "Deliver a reversible line codec"}, "human")["id"]


def test_task_lifecycle_preserves_dependency_and_evidence(rig):
    board = rig.board
    objective = authorize(board)
    first = create(board, objective, write_scope=["modules/encoder/"])["id"]
    second = create(board, objective, title="Verify the codec", dependencies=[first], priority=10)["id"]
    assert board.handle("task.list", {}, "manager")[0]["id"] == second
    with pytest.raises(ValueError, match="dependencies"):
        board.handle("task.assign", {"id": second, "seat": "testing"}, "manager")

    board.handle("task.assign", {"id": first, "seat": "encoder"}, "manager")
    with pytest.raises(ValueError, match="assigned seat"):
        board.handle("task.start", {"id": first}, "testing")
    with pytest.raises(ValueError, match="expected started"):
        board.handle("task.submit", {"id": first, "evidence": "Examples pass"}, "encoder")
    board.handle("task.start", {"id": first}, "encoder")
    stalled = board.handle("task.stall", {"id": first, "reason": "Need character contract"}, "encoder")
    assert stalled["reason"] == "Need character contract"
    assert board.active("encoder")[0]["status"] == "stalled"
    assert board.handle("task.resume", {"id": first}, "encoder")["reason"] is None
    submitted = board.handle("task.submit", {"id": first, "evidence": "Round trips pass"}, "encoder")
    assert submitted["status"] == "submitted"
    assert not board.active("encoder")
    assert board.outstanding()[0]["ready"] is False
    with pytest.raises(ValueError, match="Project Manager"):
        board.handle("task.accept", {"id": first}, "encoder")

    accepted = board.handle("task.accept", {"id": first}, "manager")
    assert (accepted["status"], accepted["evidence"], accepted["result"]) == (
        "completed", "Round trips pass", "accepted",
    )
    assert board.outstanding()[0]["ready"] is True
    assert board.handle("task.assign", {"id": second, "seat": "testing"}, "manager")["owner"] == "testing"
    assert [tuple(row) for row in rig.db.execute("SELECT sender, recipient, task, kind FROM queued")] == [
        ("manager", "encoder", first, "assignment"),
        ("encoder", "manager", first, "result"),
        ("encoder", "manager", first, "result"),
        ("manager", "testing", second, "assignment"),
    ]


def test_objective_authority_scope_and_capacity(rig):
    board = rig.board
    with pytest.raises(ValueError, match="human operator"):
        board.handle("objective.create", {"body": "Unapproved work"}, "manager")
    with pytest.raises(ValueError, match="approved human objective"):
        create(board, "O999")
    objective = authorize(board)
    with pytest.raises(ValueError, match="Project Manager"):
        board.handle("task.create", {"objective": objective}, "strategist")
    with pytest.raises(ValueError, match="repository-relative"):
        create(board, objective, write_scope=["../other"])
    (rig.path / "linked").symlink_to(rig.path / "modules")
    with pytest.raises(ValueError, match="symlink"):
        create(board, objective, write_scope=["linked/encoder"])
    first = create(board, objective, write_scope=["modules/encoder"])["id"]
    second = create(board, objective)["id"]
    with pytest.raises(ValueError, match="writable ownership"):
        board.handle("task.assign", {"id": first, "seat": "testing"}, "manager")
    with pytest.raises(ValueError, match="to itself"):
        board.handle("task.assign", {"id": second, "seat": "manager"}, "manager")
    board.handle("task.assign", {"id": first, "seat": "encoder"}, "manager")
    with pytest.raises(ValueError, match="assignment limit"):
        board.handle("task.assign", {"id": second, "seat": "encoder"}, "manager")


def test_rejection_and_history_survive_reopening_database(rig):
    board = rig.board
    objective = authorize(board)
    task = create(board, objective)["id"]
    board.handle("task.assign", {"id": task, "seat": "encoder"}, "manager")
    board.handle("task.start", {"id": task}, "encoder")
    board.handle("task.submit", {"id": task, "evidence": "ASCII examples pass"}, "encoder")
    board.handle("task.reject", {"id": task, "reason": "Add a Unicode case"}, "manager")

    with sqlite3.connect(rig.path / "project.db") as db:
        db.row_factory = sqlite3.Row
        restarted = TaskBoard(db, **rig.config, enqueue=rig.enqueue)
        saved = restarted.handle("task.show", {"id": task}, "manager")
        assert (saved["objective"], saved["owner"], saved["status"], saved["reason"], saved["result"]) == (
            objective, "encoder", "assigned", "Add a Unicode case", "rejected",
        )
        assert saved["history"][-2]["details"]["evidence"] == "ASCII examples pass"
        assert saved["history"][-1]["actor"] == "manager"
        message = db.execute("SELECT body FROM queued ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        assert "Add a Unicode case" in message
    db.close()


def test_queue_failure_rolls_back_assignment(rig):
    def fail_after_enqueue(*args, **kwargs):
        rig.enqueue(*args, **kwargs)
        raise RuntimeError("could not enqueue")

    board = TaskBoard(rig.db, **rig.config, enqueue=fail_after_enqueue)
    task = create(board, authorize(board))["id"]
    with pytest.raises(RuntimeError, match="could not enqueue"):
        board.handle("task.assign", {"id": task, "seat": "encoder"}, "manager")
    assert board.handle("task.show", {"id": task}, "manager")["status"] == "backlog"
    assert rig.db.execute("SELECT COUNT(*) FROM queued").fetchone()[0] == 0


def test_task_log_exports_existing_history_in_event_order(rig):
    board = rig.board
    objective = authorize(board)
    first = create(board, objective)["id"]
    second = create(board, objective)["id"]
    board.handle("task.assign", {"id": first, "seat": "encoder"}, "manager")

    events = board.handle("task.log", {}, "human")
    assert [event["task_id"] for event in events] == [first, second, first]
    assert [event["event_id"] for event in events] == [1, 2, 3]
    assert {event["objective_id"] for event in events} == {objective}
    assert events[-1]["details"]["owner"] == "encoder"
    assert board.handle("task.log", {"id": first}, "human") == [events[0], events[2]]
    with pytest.raises(ValueError, match="Unknown task"):
        board.handle("task.log", {"id": "T999"}, "human")
    with pytest.raises(ValueError, match="operator"):
        board.handle("task.log", {}, "manager")

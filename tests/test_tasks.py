import sqlite3

import pytest

from tinyrig.tasks import SCHEMA, TaskBoard


@pytest.fixture
def rig(tmp_path):
    db = sqlite3.connect(tmp_path / "project.db")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    board = TaskBoard(db, seats={"manager", "strategist", "encoder", "testing"}, manager="manager", now=lambda: 10)
    yield db, board
    db.close()


def test_notes_record_parallel_work_and_keep_evidence(rig):
    _, board = rig
    first = board.handle("task.create", {"title": "Encode a line", "owner": "encoder"}, "manager")
    second = board.handle("task.create", {"title": "Verify codec", "owner": "encoder", "priority": 2}, "manager")
    assert [row["id"] for row in board.handle("task.list", {"seat": "encoder"}, "manager")] == [
        second["id"], first["id"],
    ]
    failed = board.handle("task.update", {
        "id": first["id"], "status": "failed", "evidence": "Integration returned a parse error.",
    }, "encoder")
    assert failed["status"] == "failed" and failed["objective"] is None
    changed = board.handle("task.update", {"id": first["id"], "owner": "testing", "status": "started"}, "manager")
    assert changed["owner"] == "testing" and changed["evidence"] == failed["evidence"]
    assert board.handle("task.show", {"id": first["id"]}, "testing")["history"][-1]["actor"] == "manager"


def test_note_authority_is_distinct_from_human_objective_approval(rig):
    _, board = rig
    with pytest.raises(ValueError, match="human operator"):
        board.handle("objective.create", {"body": "Unapproved work"}, "manager")
    with pytest.raises(ValueError, match="Unknown objective"):
        board.handle("task.create", {"title": "Question", "objective": "O999"}, "manager")
    objective = board.handle("objective.create", {"body": "Verify a codec"}, "human")["id"]
    with pytest.raises(ValueError, match="task coordinator"):
        board.handle("task.create", {"title": "Verify a codec", "objective": objective}, "strategist")
    task = board.handle("task.create", {"title": "Verify codec", "owner": "encoder", "objective": objective}, "manager")
    with pytest.raises(ValueError, match="current owner"):
        board.handle("task.update", {"id": task["id"], "status": "started"}, "testing")
    with pytest.raises(ValueError, match="ownership"):
        board.handle("task.update", {"id": task["id"], "owner": "testing"}, "encoder")


def test_coordinator_can_own_and_reassign_work(rig):
    _, board = rig
    task = board.handle("task.create", {"title": "Draft the contract", "owner": "manager"}, "manager")
    updated = board.handle("task.update", {"id": task["id"], "status": "started"}, "manager")
    assert updated["owner"] == "manager" and updated["status"] == "started"
    handed_off = board.handle("task.update", {"id": task["id"], "owner": "encoder"}, "manager")
    assert handed_off["owner"] == "encoder" and handed_off["status"] == "started"
    reclaimed = board.handle("task.update", {"id": task["id"], "owner": "manager"}, "manager")
    assert reclaimed["owner"] == "manager"
    with pytest.raises(ValueError, match="Unknown seat"):
        board.handle("task.update", {"id": task["id"], "owner": "unknown"}, "manager")


def test_legacy_task_migration_preserves_objectives_dependencies_and_history(tmp_path):
    db = sqlite3.connect(tmp_path / "legacy.db")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA.replace("objective_seq INTEGER REFERENCES", "objective_seq INTEGER NOT NULL REFERENCES"))
    with db:
        db.execute("INSERT INTO objectives VALUES (1, 'Prior objective', 10)")
        for seq in (1, 2):
            db.execute("""
                INSERT INTO tasks (seq, objective_seq, title, description, criteria, priority, write_scope,
                                   owner, status, evidence, created_at, updated_at)
                VALUES (?, 1, 'Prior task', '', '', 0, '[]', 'encoder', 'assigned', 'Old evidence', 10, 10)
            """, (seq,))
        db.execute("INSERT INTO task_dependencies VALUES (2, 1)")
        db.execute("INSERT INTO task_history VALUES (1, 2, 'manager', 'assign', 10, '{}')")
    board = TaskBoard(db, seats={"manager", "encoder"}, manager="manager", now=lambda: 11)
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    prior = board.handle("task.show", {"id": "T002"}, "human")
    assert prior["dependencies"] == ["T001"] and prior["objective"] == "O001"
    assert prior["evidence"] == "Old evidence" and prior["history"][0]["action"] == "assign"
    new = board.handle("task.create", {"title": "An unlinked note"}, "manager")
    assert new["id"] == "T003" and new["objective"] is None
    db.close()


def test_task_log_exports_edits_in_order(rig):
    _, board = rig
    first = board.handle("task.create", {"title": "Encode"}, "manager")["id"]
    second = board.handle("task.create", {"title": "Verify"}, "human")["id"]
    board.handle("task.update", {"id": first, "next_step": "Read the examples"}, "manager")
    events = board.handle("task.log", {}, "human")
    assert [(e["event_id"], e["task_id"], e["action"]) for e in events] == [
        (1, first, "create"), (2, second, "create"), (3, first, "update"),
    ]
    assert events[2]["details"] == {"next_step": "Read the examples"}
    assert board.handle("task.log", {"id": first}, "human") == [events[0], events[2]]
    with pytest.raises(ValueError, match="operator"):
        board.handle("task.log", {}, "manager")

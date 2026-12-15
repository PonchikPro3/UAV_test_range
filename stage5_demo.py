"""Run the stage 5 scenario through the public CLI and save its evidence."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys

from range_ops import ROOT, VERSION, database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for the database and evidence")
    output = parser.parse_args().output.resolve()
    output.mkdir(parents=True)
    db_path = output / "range.sqlite3"
    transcript = []

    def step(name, *args, exit_code=0, expect=None, plain=False):
        command = [sys.executable, str(ROOT / "range_app.py"), "--db", str(db_path), *args]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if result.returncode != exit_code:
            raise RuntimeError(f"{name}: expected exit {exit_code}, got {result.returncode}\n"
                               f"{result.stdout}{result.stderr}")
        actual = result.stdout.strip() if plain else json.loads(result.stdout) if result.stdout else None
        if expect and any(actual.get(key) != value for key, value in expect.items()):
            raise RuntimeError(f"{name}: expected {expect}, got {actual}")
        transcript.append({"step": name, "args": [arg.replace(str(output), "<output>") for arg in args],
                           "exit_code": result.returncode,
                           "response": actual, "error": result.stderr.strip()})
        print(f"{name}: OK (exit {result.returncode})")
        return actual

    at = "2026-11-02T"
    moscow = "+03:00"
    t10, t11, t12, t13, t14 = (f"{at}{h}:00:00{moscow}" for h in (10, 11, 12, 13, 14))
    start_ok = "2026-11-02T09:00:00.000000+00:00"
    end_move = "2026-11-02T11:00:00.000000+00:00"
    step("init", "init", "--demo", expect={"schema_version": 1})
    step("register", "submit", "R-001", "CLIENT-1", "UAV-01", "STANDARD", expect={"status": "SUBMITTED"})
    for code, expiry in (("PILOT", "2026-12-31T23:59:59+03:00"),
                         ("PROGRAM", "2026-11-03T00:00:00+03:00"), ("CHECKLIST", t11)):
        step(f"document-{code}", "document", "R-001", code, "OP-1", "--file", f"demo:{code}",
             "--expires", expiry, expect={"approved": True})

    def book(name, start, end, **conditions):
        return step(name, "book", "R-001", "TEST-001", "A", start, end, "DSP-1", **conditions)

    book("conflicting-slot", t10, t11, exit_code=3, expect={"ready": True, "can_book": False,
         "conflicts": ["T1:SAME_ZONE", "T2:ADJACENT_INTERFERENCE", "T3:SAME_UAV"]})
    book("free-slot-expired-document", t12, t13, exit_code=3, expect={"can_book": False, "conflicts": [],
         "document_failures": ["CHECKLIST"]})
    step("renew-checklist", "document", "R-001", "CHECKLIST", "OP-1", "--file", "demo:CHECKLIST-2",
         "--expires", t13)
    book("book-free-slot", t12, t13, expect={"status": "APPROVED", "rescheduled": False, "start_at": start_ok})
    book("reject-move", t13, t14, exit_code=3, expect={"document_failures": ["CHECKLIST"], "conflicts": []})
    retained = step("read-retained-slot", "show", "R-001", "CLIENT-1")
    if len(retained["tests"]) != 1 or retained["tests"][0]["start_at"] != start_ok:
        raise RuntimeError("The rejected move did not retain the old booking")
    step("renew-for-move", "document", "R-001", "CHECKLIST", "OP-1", "--file", "demo:CHECKLIST-3",
         "--expires", t14)
    book("move-booking", t13, t14, expect={"status": "APPROVED", "rescheduled": True, "end_at": end_move})
    step("authorize-start", "start", "TEST-001", "ENG-1", expect={"status": "RUNNING"})
    telemetry = ROOT / "data/telemetry.csv"
    digest = hashlib.sha256(telemetry.read_bytes()).hexdigest()
    step("import-telemetry", "import", "TEST-001", "ENG-1", "data/telemetry.csv",
         expect={"status": "DRAFT", "result": "FAILED", "samples": 5, "violation_count": 4,
                 "telemetry_sha256": digest})
    before = step("engineer-reads-draft", "protocol", "TEST-001", "ENG-1", expect={"status": "DRAFT"})
    step("client-cannot-read-draft", "protocol", "TEST-001", "CLIENT-1", exit_code=2)
    invalid = output / "invalid.csv"
    invalid.write_text("time_s,x_m,y_m,height_m,speed_m_s,battery_pct\n0,0,0,0,0,100\n0,0,0,0,0,100\n",
                       encoding="utf-8")
    step("reject-invalid-replacement", "import", "TEST-001", "ENG-1", str(invalid), exit_code=2)
    after = step("draft-survives", "protocol", "TEST-001", "ENG-1")
    if before != after:
        raise RuntimeError("The draft changed after an invalid import")
    step("approve", "approve", "TEST-001", "ENG-1", expect={"status": "APPROVED", "result": "FAILED"})
    approved = step("client-reads-approved", "protocol", "TEST-001", "CLIENT-1",
                    expect={"status": "APPROVED", "approved_by": "ENG-1"})
    text = step("export-text", "protocol", "TEST-001", "CLIENT-1", "--format", "text", plain=True)
    step("application-completed", "show", "R-001", "CLIENT-1", expect={"status": "COMPLETED"})

    with database(db_path) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_key_errors = db.execute("PRAGMA foreign_key_check").fetchall()
        counts = db.execute("""SELECT
            (SELECT count(*) FROM telemetry_sample) AS samples,
            (SELECT count(*) FROM violation) AS violations,
            (SELECT count(*) FROM protocol) AS protocols""").fetchone()
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")]
        indexed = db.execute("""EXPLAIN QUERY PLAN SELECT test_id FROM test_run
            WHERE status IN ('PLANNED','APPROVED','RUNNING') AND start_at < ? AND end_at > ?""",
            (end_move, start_ok)).fetchall()
    if integrity != "ok" or foreign_key_errors or tuple(counts) != (5, 4, 1):
        raise RuntimeError("SQLite integrity check or stored result does not match the scenario")
    evidence = {"version": VERSION, "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                "checks": {"integrity": integrity, "foreign_key_errors": len(foreign_key_errors),
                           "counts": dict(counts), "tables": tables, "slot_plan": [row[3] for row in indexed]},
                "steps": transcript}
    for path, obj in (("demo.json", evidence), ("protocol.json", approved)):
        (output / path).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "protocol.txt").write_text(text + "\n", encoding="utf-8")
    print(f"SQLite: {integrity}; tables={len(tables)}; samples={counts['samples']}; violations={counts['violations']}")
    print(f"Evidence: {output}")


if __name__ == "__main__":
    main()

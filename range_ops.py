"""SQLite workflow and the adapter to the existing Java planner."""
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from analytics.procedural import LIMITS, analyze_stream, build_protocol
from run_demo import run

ROOT = Path(__file__).resolve().parent
VERSION = "0.5.0"
SCHEMA_VERSION = 1


class SlotDenied(ValueError):
    def __init__(self, decision):
        super().__init__("Интервал не прошёл проверку")
        self.decision = decision


@contextmanager
def database(path, *, create=False):
    if not create and not path.is_file():
        raise ValueError(f"База не найдена: {path}. Выполните init.")
    connection = sqlite3.connect(path, isolation_level=None, timeout=15)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        if not create and connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise ValueError("Неподдерживаемая версия базы")
        yield connection
    finally:
        connection.close()


@contextmanager
def transaction(db, *, write=False):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def utc(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value):
        raise ValueError("Укажите дату в ISO 8601 с часовым смещением и точностью до микросекунд")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(
        timespec="microseconds")


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError(f"Некорректный идентификатор: {value!r}")
    return value


def one(db, sql, args, explanation):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise ValueError(explanation)
    return row


def actor(db, user_id, role=None):
    row = one(db, "SELECT * FROM user_account WHERE user_id = ?", (user_id,), "Пользователь не найден")
    if role and row["role"] != role:
        raise ValueError(f"Для действия необходима роль {role}")
    return row


def initialize(db, demo):
    if db.execute("PRAGMA user_version").fetchone()[0] != 0:
        raise ValueError("База уже инициализирована")
    source = (ROOT / "database/schema.sql").read_text(encoding="utf-8")
    if demo:
        source += (ROOT / "database/demo_catalog.sql").read_text(encoding="utf-8")
    # executescript may commit a pending transaction. Start this transaction in the script.
    try:
        db.executescript("BEGIN IMMEDIATE;\n" + source)
        if demo:
            with (ROOT / "data/schedule.csv").open(newline="", encoding="utf-8") as schedule:
                for row in csv.DictReader(schedule):
                    app_id = "DEMO-" + row["test_id"]
                    db.execute("INSERT INTO application VALUES (?, ?, 'CLIENT-1', ?, ?)",
                               (app_id, row["uav_id"], "NEIGHBOR" if row["interference"] == "true" else "STANDARD",
                                "SUBMITTED" if row["status"] == "CANCELLED" else "SCHEDULED"))
                    db.execute("""INSERT INTO test_run (test_id, application_id, zone_id, scheduled_by,
                                                       start_at, end_at, status)
                                  VALUES (?, ?, ?, 'DSP-1', ?, ?, ?)""",
                               (row["test_id"], app_id, row["zone_id"], utc(row["start"]),
                                utc(row["end"]), row["status"]))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"schema_version": SCHEMA_VERSION, "demo_catalog": demo}


def submit(db, application, requester, aircraft, scenario):
    customer = actor(db, requester, "REQUESTER")
    owner = one(db, "SELECT organization_id FROM aircraft WHERE aircraft_id = ?", (aircraft,), "Аппарат не найден")
    if customer["organization_id"] != owner["organization_id"]:
        raise ValueError("Аппарат не принадлежит организации заявителя")
    db.execute("INSERT INTO application VALUES (?, ?, ?, ?, 'SUBMITTED')",
               (identifier(application), aircraft, requester, scenario))
    return {"application_id": application, "status": "SUBMITTED"}


def document(db, application, kind, operator, approved, file_uri, expires):
    actor(db, operator, "OPERATOR")
    one(db, """SELECT 1 FROM application JOIN checklist_requirement USING (scenario_id)
               WHERE application_id = ? AND document_type = ?""",
        (application, identifier(kind)), "Тип документа не входит в комплект заявки")
    end = utc(expires) if expires is not None else None
    if approved and end is None:
        raise ValueError("Для подтверждения документа нужен срок действия")
    db.execute("""INSERT INTO document_check VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (application_id, document_type) DO UPDATE SET
                 approved_by=excluded.approved_by, approved=excluded.approved,
                 expires_at=excluded.expires_at, file_uri=excluded.file_uri""",
               (application, kind, operator, approved, end, file_uri))
    return {"application_id": application, "document_type": kind, "approved": approved, "expires_at": end}


@contextmanager
def java_planner():
    javac = os.environ.get("JAVAC") or shutil.which("javac")
    if not javac:
        raise ValueError("Установите JDK 11+ или укажите полный путь к javac в JAVAC")
    javac = Path(javac).resolve()
    java = javac.with_name("java.exe" if os.name == "nt" else "java")
    if not java.is_file():
        raise ValueError("Требуются java и javac из одной установки JDK")
    with TemporaryDirectory(prefix="range-java-") as directory:
        build = Path(directory)
        sources = ["ProceduralAlgorithms.java", "PlanningService.java", "ObjectOrientedPlanning.java"]
        run([javac, "-encoding", "UTF-8", "--release", "11", "-d", build,
             *(ROOT / "backend" / name for name in sources)])
        yield java, build


def evaluate_slot(db, planner, app_id, test_id, zone, start, end):
    application = one(db, "SELECT * FROM application JOIN scenario USING (scenario_id) WHERE application_id = ?",
                      (app_id,), "Заявка не найдена")
    one(db, "SELECT 1 FROM zone WHERE zone_id = ?", (zone,), "Зона не найдена")
    docs = list(db.execute("""
        SELECT r.document_type, d.approved, d.expires_at
        FROM checklist_requirement r LEFT JOIN document_check d
          ON d.application_id = ? AND d.document_type = r.document_type
        WHERE r.scenario_id = ? ORDER BY r.document_type
        """, (app_id, application["scenario_id"])))
    if not docs:
        raise ValueError("Для сценария не задан перечень документов")
    neighbors = db.execute("""
        SELECT zone_b FROM zone_neighbor WHERE zone_a = ?
        UNION ALL SELECT zone_a FROM zone_neighbor WHERE zone_b = ?
        """, (zone, zone))
    bookings = db.execute("""
        SELECT t.test_id, t.zone_id, a.aircraft_id, t.start_at, t.end_at, t.status, s.interference
        FROM test_run t JOIN application a USING (application_id) JOIN scenario s USING (scenario_id)
        WHERE t.status IN ('PLANNED', 'APPROVED', 'RUNNING') AND t.start_at < ? AND t.end_at > ?
        ORDER BY t.test_id
        """, (end, start))

    java, build = planner
    # Keep the stage 4 file contract at the boundary. All values come from the DB or validated input.
    properties = {
        "test_id": test_id, "zone_id": identifier(zone), "uav_id": identifier(application["aircraft_id"]),
        "start": start, "end": end, "interference": str(bool(application["interference"])).lower(),
        "adjacent_zones": ",".join(identifier(row[0]) for row in neighbors),
        "required_docs": ",".join(identifier(row["document_type"]) for row in docs),
    }
    for row in docs:
        prefix = "document." + row["document_type"]
        properties[prefix + ".approved"] = str(bool(row["approved"])).lower()
        if row["expires_at"]:
            properties[prefix + ".expires"] = utc(row["expires_at"])
    with TemporaryDirectory(prefix="slot-") as directory:
        target = Path(directory) / "target.properties"
        schedule = Path(directory) / "schedule.csv"
        target.write_text("".join(f"{key}={value}\n" for key, value in properties.items()), encoding="utf-8")
        with schedule.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(("test_id", "zone_id", "uav_id", "start", "end", "status", "interference"))
            for booking in bookings:
                writer.writerow((*booking[:6], str(bool(booking[6])).lower()))
        output, _ = run([java, "-cp", build, "ObjectOrientedPlanning", target, schedule])
    decision = json.loads(output)
    if not decision["can_book"]:
        raise SlotDenied(decision)
    return decision


def book(db, planner, application, test, zone, start, end, dispatcher):
    actor(db, dispatcher, "DISPATCHER")
    start, end = utc(start), utc(end)
    if start >= end:
        raise ValueError("Начало должно предшествовать окончанию интервала")
    previous = db.execute("SELECT application_id, status FROM test_run WHERE test_id = ?", (identifier(test),)).fetchone()
    if previous and (previous["application_id"] != application or previous["status"] not in ("PLANNED", "APPROVED")):
        raise ValueError("Можно перенести только запланированное испытание этой заявки")
    result = evaluate_slot(db, planner, application, test, zone, start, end)
    db.execute("""INSERT INTO test_run (test_id, application_id, zone_id, scheduled_by, start_at, end_at, status)
               VALUES (?, ?, ?, ?, ?, ?, 'APPROVED')
               ON CONFLICT (test_id) DO UPDATE SET zone_id=excluded.zone_id,
                 scheduled_by=excluded.scheduled_by, start_at=excluded.start_at,
                 end_at=excluded.end_at, status=excluded.status""",
               (test, application, zone, dispatcher, start, end))
    db.execute("UPDATE application SET status = 'SCHEDULED' WHERE application_id = ?", (application,))
    return {**result, "status": "APPROVED", "rescheduled": previous is not None, "start_at": start, "end_at": end}


def start_test(db, planner, test, engineer):
    actor(db, engineer, "ENGINEER")
    row = one(db, "SELECT * FROM test_run WHERE test_id = ?", (test,), "Испытание не найдено")
    if row["status"] != "APPROVED":
        raise ValueError("Подготовить к испытанию можно только подтверждённую бронь")
    evaluate_slot(db, planner, row["application_id"], test, row["zone_id"], row["start_at"], row["end_at"])
    timestamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    db.execute("UPDATE test_run SET status = 'RUNNING', started_by = ?, started_at = ? WHERE test_id = ?",
               (engineer, timestamp, test))
    return {"test_id": test, "status": "RUNNING", "confirmed_by": engineer}


def intake(db, test, engineer, payload):
    actor(db, engineer, "ENGINEER")
    config = one(db, """
        SELECT t.status, s.height_max, s.speed_max, s.battery_min, z.x_min, z.x_max, z.y_min, z.y_max
        FROM test_run t JOIN application a USING (application_id)
        JOIN scenario s USING (scenario_id) JOIN zone z USING (zone_id) WHERE t.test_id = ?
        """, (test,), "Испытание не найдено")
    if config["status"] != "RUNNING":
        raise ValueError("Импорт доступен для начатого испытания до утверждения протокола")
    # Replace the draft and its normalized rows in the calling transaction.
    db.execute("DELETE FROM telemetry_sample WHERE test_id = ?", (test,))

    def insert_sample(*sample):
        db.execute("INSERT INTO telemetry_sample VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (test, *sample))

    analysis = analyze_stream(BytesIO(payload), {k: config[k] for k in LIMITS}, insert_sample)
    db.executemany("""INSERT INTO violation (test_id, seq_no, code, actual_value, limit_value)
                   VALUES (?, ?, ?, ?, ?)""",
                   ((test, v["seq_no"], v["code"], v["actual_value"], v["limit_value"])
                    for v in analysis["violations"]))
    protocol = build_protocol(test, analysis)
    db.execute("""
        INSERT INTO protocol (test_id, uploaded_by, result, status, telemetry_sha256, source_csv,
                              limits_json, method, generated_at)
        VALUES (?, ?, ?, 'DRAFT', ?, ?, ?, ?, ?)
        ON CONFLICT (test_id) DO UPDATE SET uploaded_by=excluded.uploaded_by, result=excluded.result,
           telemetry_sha256=excluded.telemetry_sha256, source_csv=excluded.source_csv,
           limits_json=excluded.limits_json, method=excluded.method, generated_at=excluded.generated_at
        """, (test, engineer, analysis["result"], protocol["telemetry_sha256"], payload,
              json.dumps(analysis["limits"], allow_nan=False), protocol["method"], protocol["generated_at"]))
    return {"test_id": test, "status": "DRAFT", "result": analysis["result"],
            "samples": analysis["samples"], "violation_count": analysis["violation_count"],
            "telemetry_sha256": protocol["telemetry_sha256"]}


def approve(db, test, engineer):
    actor(db, engineer, "ENGINEER")
    row = one(db, """SELECT t.application_id, p.result
                     FROM test_run t JOIN protocol p USING (test_id)
                     WHERE t.test_id = ? AND t.status = 'RUNNING' AND p.status = 'DRAFT'""",
              (test,), "Для утверждения нужен проект протокола начатого испытания")
    timestamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    db.execute("UPDATE protocol SET status = 'APPROVED', approved_by = ?, approved_at = ? WHERE test_id = ?",
               (engineer, timestamp, test))
    db.execute("UPDATE test_run SET status = 'COMPLETED' WHERE test_id = ?", (test,))
    db.execute("""UPDATE application SET status = 'COMPLETED' WHERE application_id = ?
                   AND NOT EXISTS (SELECT 1 FROM test_run WHERE application_id = ?
                                   AND status IN ('PLANNED', 'APPROVED', 'RUNNING'))""",
               (row["application_id"], row["application_id"]))
    return {"test_id": test, "status": "APPROVED", "result": row["result"], "approved_by": engineer}


def show_application(db, app_id, user):
    account = actor(db, user)
    application = one(db, "SELECT * FROM application WHERE application_id = ?", (app_id,), "Заявка не найдена")
    if account["role"] == "REQUESTER" and application["requester_id"] != user:
        raise ValueError("Недоступная заявка")
    docs = db.execute("SELECT * FROM document_check WHERE application_id = ? ORDER BY document_type", (app_id,))
    tests = db.execute("""SELECT t.*, p.status AS protocol_status, p.result
                          FROM test_run t LEFT JOIN protocol p USING (test_id)
                          WHERE t.application_id = ? ORDER BY t.start_at, t.test_id""", (app_id,))
    visible_tests = [dict(row) for row in tests]
    if account["role"] == "REQUESTER":
        for test in visible_tests:
            if test["protocol_status"] != "APPROVED":
                test["protocol_status"] = test["result"] = None
    return {**dict(application), "documents": [dict(row) for row in docs], "tests": visible_tests}


def get_protocol(db, test, user):
    account = actor(db, user)
    row = one(db, """SELECT p.protocol_id, p.status, p.result, p.method, p.generated_at, p.approved_at,
                            p.approved_by, p.uploaded_by, p.telemetry_sha256, p.limits_json, a.requester_id
                     FROM protocol p JOIN test_run t USING (test_id)
                     JOIN application a USING (application_id) WHERE p.test_id = ?""",
              (test,), "Протокол не найден")
    if account["role"] != "ENGINEER" and not (
        account["role"] == "REQUESTER" and row["requester_id"] == user and row["status"] == "APPROVED"
    ):
        raise ValueError("Протокол недоступен для этой роли или ещё не утверждён")
    stats = db.execute("""
        SELECT count(*) AS samples, max(height_m) AS max_height_m, max(speed_m_s) AS max_speed_m_s,
               min(battery_pct) AS min_battery_pct FROM telemetry_sample WHERE test_id = ?
        """, (test,)).fetchone()
    violations = [dict(v) for v in db.execute("""
        SELECT s.record_no AS row, v.seq_no, s.time_s, v.code, v.actual_value, v.limit_value
        FROM violation v JOIN telemetry_sample s USING (test_id, seq_no)
        WHERE v.test_id = ? ORDER BY v.seq_no, v.violation_id
        """, (test,))]
    result = {key: row[key] for key in ("protocol_id", "status", "method", "generated_at",
                                      "approved_at", "approved_by", "uploaded_by", "telemetry_sha256")}
    result["test_id"] = test
    result["analysis"] = {**dict(stats), "limits": json.loads(row["limits_json"]),
                          "violations": violations, "violation_count": len(violations),
                          "result": row["result"], "telemetry_sha256": row["telemetry_sha256"]}
    return result

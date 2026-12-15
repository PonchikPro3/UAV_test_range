from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from analytics.procedural import render_text
import range_ops as app

AT = "2026-11-02T"
BEGIN = AT + "12:00:00+03:00"
END = AT + "13:00:00+03:00"
INVALID = b"time_s,x_m,y_m,height_m,speed_m_s,battery_pct\n0,0,0,0,0,100\n0,0,0,0,0,100\n"
PASS = b"time_s,x_m,y_m,height_m,speed_m_s,battery_pct\n0,100,100,120,15,20\n"
DATA = app.ROOT / "data"


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        context = app.java_planner()
        cls.planner = context.__enter__()
        cls.addClassCleanup(context.__exit__, None, None, None)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "range.sqlite3"
        self.db = self.enterContext(app.database(self.path, create=True))
        app.initialize(self.db, True)
        with app.transaction(self.db, write=True):
            self.submit("R-001")

    def submit(self, app_id):
        return app.submit(self.db, app_id, "CLIENT-1", "UAV-01", "STANDARD")

    def docs(self, checklist=END, app_id="R-001"):
        for code, expiry in (("PILOT", END), ("PROGRAM", END), ("CHECKLIST", checklist)):
            app.document(self.db, app_id, code, "OP-1", True, f"fixture:{code}", expiry)

    def book(self, start=BEGIN, end=END, *, test="RANGE-1", app_id="R-001"):
        return app.book(self.db, self.planner, app_id, test, "A", start, end, "DSP-1")

    def prepare(self):
        with app.transaction(self.db, write=True):
            self.docs()
            self.book()
            app.start_test(self.db, self.planner, "RANGE-1", "ENG-1")

    def test_registration_persists_and_checks_aircraft_ownership(self):
        with app.database(self.path) as reopened:
            self.assertEqual(app.show_application(reopened, "R-001", "CLIENT-1")["status"], "SUBMITTED")
        self.db.execute("INSERT INTO organization VALUES ('OTHER', 'Other', '0000000001')")
        self.db.execute("INSERT INTO user_account VALUES ('OTHER-CLIENT', 'OTHER', 'other', 'REQUESTER')")
        with self.assertRaisesRegex(ValueError, "не принадлежит"), app.transaction(self.db, write=True):
            app.submit(self.db, "WRONG", "OTHER-CLIENT", "UAV-01", "STANDARD")
        with self.assertRaisesRegex(ValueError, "Недоступная"):
            app.show_application(self.db, "R-001", "OTHER-CLIENT")
        with self.assertRaises(sqlite3.IntegrityError), app.transaction(self.db, write=True):
            self.submit("R-001")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM application WHERE application_id = 'R-001'").fetchone()[0], 1)

    def test_document_checks_roles_types_and_missing_requirements(self):
        for kind, user, expires in (("PILOT", "CLIENT-1", END),
                                    ("OTHER", "OP-1", END), ("PILOT", "OP-1", None)):
            with self.subTest(kind=kind, user=user), self.assertRaises(ValueError), app.transaction(self.db, write=True):
                app.document(self.db, "R-001", kind, user, True, "fixture", expires)
        with self.assertRaises(app.SlotDenied) as err, app.transaction(self.db, write=True):
            self.book()
        self.assertEqual(err.exception.decision["document_failures"], ["CHECKLIST", "PILOT", "PROGRAM"])

    def test_conflicts_and_expired_free_slot_write_no_booking(self):
        with app.transaction(self.db, write=True):
            self.docs(AT + "11:00:00+03:00")
        with self.assertRaises(app.SlotDenied) as conflict, app.transaction(self.db, write=True):
            self.book(AT + "10:00:00+03:00", AT + "11:00:00+03:00")
        self.assertEqual(conflict.exception.decision["conflicts"],
                         ["T1:SAME_ZONE", "T2:ADJACENT_INTERFERENCE", "T3:SAME_UAV"])
        with self.assertRaises(app.SlotDenied) as expired, app.transaction(self.db, write=True):
            self.book()
        self.assertEqual(expired.exception.decision["document_failures"], ["CHECKLIST"])
        self.assertEqual(expired.exception.decision["conflicts"], [])
        self.assertEqual(app.show_application(self.db, "R-001", "CLIENT-1")["tests"], [])
        with app.transaction(self.db, write=True):
            self.docs()
            accepted = self.book()
        self.assertTrue(accepted["can_book"])
        self.assertEqual(accepted["end_at"], app.utc(END))

    def test_reschedule_rechecks_and_preserves_old_slot_on_denial(self):
        with app.transaction(self.db, write=True):
            self.docs()
            self.book()
        with self.assertRaises(app.SlotDenied) as denied, app.transaction(self.db, write=True):
            self.book(END, AT + "14:00:00+03:00")
        self.assertEqual(denied.exception.decision["conflicts"], [])
        self.assertEqual(app.show_application(self.db, "R-001", "CLIENT-1")["tests"][0]["end_at"], app.utc(END))
        with app.transaction(self.db, write=True):
            self.book(AT + "11:30:00+03:00", AT + "12:00:00+03:00")
        self.assertEqual(app.show_application(self.db, "R-001", "CLIENT-1")["tests"][0]["start_at"],
                         app.utc(AT + "11:30:00+03:00"))

    def test_start_rechecks_revoked_document(self):
        with app.transaction(self.db, write=True):
            self.docs()
            self.book()
            app.document(self.db, "R-001", "CHECKLIST", "OP-1", False, "fixture", None)
        with self.assertRaises(app.SlotDenied), app.transaction(self.db, write=True):
            app.start_test(self.db, self.planner, "RANGE-1", "ENG-1")
        self.assertEqual(app.show_application(self.db, "R-001", "CLIENT-1")["tests"][0]["status"], "APPROVED")

    def test_approval_and_reopening_preserve_the_normalized_report_and_source(self):
        self.prepare()
        payload = (DATA / "telemetry.csv").read_bytes()
        with app.transaction(self.db, write=True):
            draft = app.intake(self.db, "RANGE-1", "ENG-1", payload)
        self.assertEqual((draft["samples"], draft["violation_count"], draft["result"]), (5, 4, "FAILED"))
        with self.assertRaisesRegex(ValueError, "Протокол недоступен"):
            app.get_protocol(self.db, "RANGE-1", "CLIENT-1")
        with self.assertRaisesRegex(ValueError, "роль ENGINEER"), app.transaction(self.db, write=True):
            app.approve(self.db, "RANGE-1", "OP-1")
        with app.transaction(self.db, write=True):
            approved = app.approve(self.db, "RANGE-1", "ENG-1")
        self.assertEqual((approved["status"], approved["result"]), ("APPROVED", "FAILED"))
        with self.assertRaises(ValueError), app.transaction(self.db, write=True):
            app.intake(self.db, "RANGE-1", "ENG-1", PASS)
        with app.database(self.path) as reopened:
            report = app.get_protocol(reopened, "RANGE-1", "CLIENT-1")
            application = app.show_application(reopened, "R-001", "CLIENT-1")
            self.assertEqual(application["status"], "COMPLETED")
            self.assertEqual(report["analysis"]["violation_count"], 4)
            self.assertEqual(report["telemetry_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(reopened.execute("SELECT source_csv FROM protocol").fetchone()[0], payload)
            self.assertIn("Утвердил: ENG-1", render_text(report))
            self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_invalid_csv_rolls_back_first_import_and_replacement(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, "Time must increase"), app.transaction(self.db, write=True):
            app.intake(self.db, "RANGE-1", "ENG-1", INVALID)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM telemetry_sample").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM protocol").fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, "нужен проект"), app.transaction(self.db, write=True):
            app.approve(self.db, "RANGE-1", "ENG-1")
        with app.transaction(self.db, write=True):
            app.intake(self.db, "RANGE-1", "ENG-1", (DATA / "telemetry.csv").read_bytes())
        previous = app.get_protocol(self.db, "RANGE-1", "ENG-1")
        with self.assertRaises(ValueError), app.transaction(self.db, write=True):
            app.intake(self.db, "RANGE-1", "ENG-1", INVALID)
        self.assertEqual(app.get_protocol(self.db, "RANGE-1", "ENG-1"), previous)
        with app.transaction(self.db, write=True):
            app.intake(self.db, "RANGE-1", "ENG-1", PASS)
        replacement = app.get_protocol(self.db, "RANGE-1", "ENG-1")
        self.assertEqual(replacement["protocol_id"], previous["protocol_id"])
        self.assertEqual((replacement["status"], replacement["analysis"]["result"]), ("DRAFT", "PASSED"))
        self.assertEqual(replacement["analysis"]["violations"], [])

    def test_sqlite_enforces_parent_links_and_bounds(self):
        mutations = (
            ("INSERT INTO application VALUES ('X','NO-AIRCRAFT','CLIENT-1','STANDARD','SUBMITTED')", ()),
            ("INSERT INTO zone_neighbor VALUES ('B','A')", ()),
            ("UPDATE zone SET x_max=x_min WHERE zone_id='A'", ()),
            ("UPDATE test_run SET end_at=start_at WHERE test_id='T1'", ()),
            ("INSERT INTO violation (test_id, seq_no, code, actual_value, limit_value) "
             "VALUES ('T1', 42, 'HEIGHT_LIMIT', 121, 120)", ()),
        )
        for sql, params in mutations:
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), app.transaction(self.db, write=True):
                self.db.execute(sql, params)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_parallel_requests_cannot_book_the_same_slot(self):
        with app.transaction(self.db, write=True):
            self.submit("R-002")
            self.docs(app_id="R-001")
            self.docs(app_id="R-002")
        barrier = Barrier(2)

        def reserve(number):
            with app.database(self.path) as db:
                barrier.wait(timeout=15)
                try:
                    with app.transaction(db, write=True):
                        app.book(db, self.planner, f"R-00{number}", f"RANGE-{number}", "A",
                                 BEGIN, END, "DSP-1")
                    return "booked"
                except app.SlotDenied as error:
                    self.assertTrue(error.decision["conflicts"])
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(reserve, (1, 2)), ["booked", "conflict"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM test_run WHERE test_id LIKE 'RANGE-%'").fetchone()[0], 1)

    def test_invalid_time_is_rejected_before_planning(self):
        with app.transaction(self.db, write=True):
            self.docs()
        for start, end in ((END, END), ("2026-11-02T10:00:00", END)):
            with self.subTest(start=start), self.assertRaises(ValueError), app.transaction(self.db, write=True):
                self.book(start, end)

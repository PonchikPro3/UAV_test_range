import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import run_demo


class CommandTests(unittest.TestCase):
    def test_success_returns_both_streams(self):
        stdout, stderr = run_demo.run([
            sys.executable, "-c", "import sys; print(42); print('notice', file=sys.stderr)"
        ])
        self.assertEqual((stdout, stderr), ("42", "notice"))

    def test_silent_failure_names_command_and_exit_code(self):
        with self.assertRaises(RuntimeError) as context:
            run_demo.run([sys.executable, "-c", "raise SystemExit(7)"])
        message = str(context.exception)
        self.assertIn(sys.executable, message)
        self.assertIn("exit 7", message)

    def test_failure_labels_stdout_and_stderr(self):
        with self.assertRaises(RuntimeError) as context:
            run_demo.run([
                sys.executable, "-c",
                "import sys; print('output'); print('diagnostic', file=sys.stderr); sys.exit(7)",
            ])
        self.assertIn("\nstdout:\noutput\nstderr:\ndiagnostic", str(context.exception))


class PublicationTests(unittest.TestCase):
    def test_repeated_success_keeps_both_complete_runs(self):
        with TemporaryDirectory() as temporary:
            runs = Path(temporary)

            def generate(_javac, _java, build, results):
                self.assertTrue(build.is_dir())
                self.assertEqual(list(runs.glob("*/verification.json")), completed)
                run_demo.write_json(results / "planning.json", {"ready": True})
                run_demo.write_json(results / "verification.json", {"ok": True})

            completed = []
            with patch.object(run_demo, "generate_results", side_effect=generate):
                first = run_demo.publish_run("javac", "java", runs)
                completed.append(first / "verification.json")
                second = run_demo.publish_run("javac", "java", runs)
            self.assertEqual(set(runs.iterdir()), {first, second})
            for run in (first, second):
                self.assertEqual(json.loads((run / "verification.json").read_text()), {"ok": True})
                self.assertTrue((run / "planning.json").is_file())

    def test_failure_after_intermediate_write_preserves_previous_run(self):
        with TemporaryDirectory() as temporary:
            runs = Path(temporary)
            previous = runs / "last-complete"
            previous.mkdir()
            run_demo.write_json(previous / "planning.json", {"ready": True})
            run_demo.write_json(previous / "verification.json", {"ok": True})
            expected = {path.name: path.read_bytes() for path in previous.iterdir()}

            def generate(_javac, _java, _build, results):
                run_demo.write_json(results / "planning.json", {"ready": False})
                raise RuntimeError("simulated telemetry failure")

            with patch.object(run_demo, "generate_results", side_effect=generate):
                with self.assertRaisesRegex(RuntimeError, "simulated telemetry failure"):
                    run_demo.publish_run("javac", "java", runs)
            self.assertEqual(list(runs.iterdir()), [previous])
            self.assertEqual({path.name: path.read_bytes() for path in previous.iterdir()}, expected)

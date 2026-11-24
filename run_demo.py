"""Verify both planners and the procedural telemetry analysis."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parent


def run(command):
    command = [str(part) for part in command]
    try:
        result = subprocess.run(command, cwd=ROOT, text=True, encoding="utf-8",
                                errors="replace", capture_output=True)
    except OSError as error:
        raise RuntimeError(f"Could not start {command[0]}: {error}") from error
    stdout, stderr = result.stdout.strip(), result.stderr.strip()
    if result.returncode:
        details = [f"Command failed (exit {result.returncode}): {subprocess.list2cmdline(command)}"]
        if stdout:
            details.append(f"stdout:\n{stdout}")
        if stderr:
            details.append(f"stderr:\n{stderr}")
        raise RuntimeError("\n".join(details))
    return stdout, stderr


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def planning_examples(java, build, results):
    target_path = ROOT / "data/target.properties"
    schedule_path = ROOT / "data/schedule.csv"
    start = "2026-11-02T12:00:00+03:00"
    end = "2026-11-02T13:00:00+03:00"
    original = target_path.read_text(encoding="utf-8")
    moved = original.replace("start=2026-11-02T10:00:00+03:00", f"start={start}").replace(
        "end=2026-11-02T11:00:00+03:00", f"end={end}")
    confirmed = moved.replace("document.CHECKLIST.expires=2026-11-02T11:00:00+03:00",
                              f"document.CHECKLIST.expires={end}")
    moved_path = results / "target_moved.properties"
    confirmed_path = results / "target_free.properties"
    moved_path.write_text(moved, encoding="utf-8")
    confirmed_path.write_text(confirmed, encoding="utf-8")

    # Each expected result covers document readiness and scheduling independently.
    cases = [
        ("planning", target_path, [], True, False, [],
         ["T1:SAME_ZONE", "T2:ADJACENT_INTERFERENCE", "T3:SAME_UAV"]),
        ("planning_moved", moved_path, ["--move", start, end], False, False, ["CHECKLIST"], []),
        ("planning_free", confirmed_path, [], True, True, [], []),
    ]
    procedural = {}
    object_oriented = {}
    for name, path, move_args, ready, can_book, failures, conflicts in cases:
        expected = {"test_id": "R-001", "ready": ready, "can_book": can_book,
                    "document_failures": failures, "conflicts": conflicts}
        stage3, _ = run([java, "-cp", build, "ProceduralAlgorithms", path, schedule_path])
        stage4, _ = run([java, "-cp", build, "ObjectOrientedPlanning",
                         target_path if move_args else path, schedule_path, *move_args])
        procedural[name] = json.loads(stage3)
        object_oriented[name] = json.loads(stage4)
        if procedural[name] != expected or object_oriented[name] != expected:
            raise AssertionError(f"{name}: expected {expected}, got {stage3} and {stage4}")
        write_json(results / f"{name}.json", procedural[name])
        print(f"{name}: {stage4}")

    write_json(results / "planning_oop.json", object_oriented)
    return procedural, object_oriented


def generate_results(javac, java, build, results):
    run([javac, "-encoding", "UTF-8", "--release", "11", "-d", build,
         ROOT / "backend/ProceduralAlgorithms.java", ROOT / "backend/AlgorithmChecks.java",
         ROOT / "backend/PlanningService.java", ROOT / "backend/ObjectOrientedPlanning.java"])
    java_checks, _ = run([java, "-cp", build, "AlgorithmChecks"])
    _, python_details = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"])
    procedural, object_oriented = planning_examples(java, build, results)
    analysis, _ = run([sys.executable, ROOT / "analytics/procedural.py", ROOT / "data/telemetry.csv",
                       ROOT / "data/limits.json", "--output", results / "protocol.json"])
    summary = {"java": java_checks, "python": python_details, "demo": analysis,
               **procedural, "planning_oop": object_oriented}
    write_json(results / "verification.json", summary)
    print(java_checks)
    print(python_details)
    print(analysis)


def publish_run(javac, java, runs):
    runs.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = runs / f"{timestamp}-{uuid4().hex}"
    with TemporaryDirectory(prefix=".in-progress-", dir=runs) as temporary:
        workspace = Path(temporary)
        build = workspace / "build"
        build.mkdir()
        results = workspace / "results"
        results.mkdir()
        generate_results(javac, java, build, results)
        # Publish all files at once on the same volume, with verification.json already present.
        results.rename(destination)
    return destination


def main():
    javac = os.environ.get("JAVAC") or shutil.which("javac")
    if not javac:
        raise SystemExit("Install JDK 11+ or set JAVAC to its compiler path")
    javac = Path(javac).resolve()
    java = javac.with_name("java.exe" if os.name == "nt" else "java")
    if not java.is_file():
        raise SystemExit("java must belong to the same JDK as javac")
    destination = publish_run(javac, java, ROOT / "results/runs")
    print(f"Results: {destination}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as error:
        raise SystemExit(str(error)) from error

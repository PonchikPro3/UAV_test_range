"""Command-line entry point for the educational testing workflow."""
import argparse
import csv
import json
from pathlib import Path
import sqlite3
import sys

from analytics.procedural import render_text
import range_ops as ops


def parser():
    cli = argparse.ArgumentParser(description="Сопровождение учебного испытания БПЛА")
    cli.add_argument("--version", action="version", version=ops.VERSION)
    cli.add_argument("--db", required=True, type=Path, help="Путь к файлу SQLite")
    commands = cli.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Создать базу")
    init.add_argument("--demo", action="store_true", help="Добавить учебный каталог и расписание")

    def with_args(name, description, *arguments):
        command = commands.add_parser(name, help=description)
        for arg in arguments:
            command.add_argument(arg)
        return command

    with_args("submit", "Зарегистрировать заявку", "application", "requester", "aircraft", "scenario")
    doc = with_args("document", "Зафиксировать проверку документа", "application", "kind", "operator")
    doc.add_argument("--file", required=True, help="Ссылка или обозначение документа")
    doc.add_argument("--expires", help="Срок по ISO 8601")
    doc.add_argument("--reject", action="store_true", help="Зафиксировать неподтверждённый документ")

    with_args("book", "Проверить и назначить или перенести интервал", "application", "test",
              "zone", "start", "end", "dispatcher")
    with_args("start", "Подтвердить подготовку и начать испытание", "test", "engineer")
    upload = with_args("import", "Разобрать CSV и записать проект протокола", "test", "engineer")
    upload.add_argument("telemetry", type=Path)
    with_args("approve", "Утвердить проект протокола", "test", "engineer")
    with_args("show", "Показать заявку и её испытания", "application", "user")
    protocol = with_args("protocol", "Получить сохранённый протокол", "test", "user")
    protocol.add_argument("--format", choices=("json", "text"), default="json")
    return cli


def execute(args):
    with ops.database(args.db, create=args.command == "init") as db:
        if args.command == "init":
            return ops.initialize(db, args.demo)
        if args.command in ("book", "start"):
            with ops.java_planner() as planner, ops.transaction(db, write=True):
                if args.command == "book":
                    return ops.book(db, planner, args.application, args.test, args.zone,
                                    args.start, args.end, args.dispatcher)
                return ops.start_test(db, planner, args.test, args.engineer)
        if args.command == "import":
            payload = args.telemetry.read_bytes()
            with ops.transaction(db, write=True):
                return ops.intake(db, args.test, args.engineer, payload)
        if args.command in ("show", "protocol"):
            with ops.transaction(db):
                if args.command == "show":
                    return ops.show_application(db, args.application, args.user)
                result = ops.get_protocol(db, args.test, args.user)
                return render_text(result) if args.format == "text" else result
        with ops.transaction(db, write=True):
            if args.command == "submit":
                return ops.submit(db, args.application, args.requester, args.aircraft, args.scenario)
            if args.command == "document":
                return ops.document(db, args.application, args.kind, args.operator, not args.reject,
                                    args.file, args.expires)
            return ops.approve(db, args.test, args.engineer)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = execute(args)
        print(result.strip() if isinstance(result, str) else json.dumps(
            result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except ops.SlotDenied as error:
        print(json.dumps(error.decision, ensure_ascii=False, indent=2))
        return 3
    except (ValueError, OSError, sqlite3.Error, csv.Error, RuntimeError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

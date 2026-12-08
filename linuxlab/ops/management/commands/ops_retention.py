"""Purge operation records past their retention period (ADR-016 section 8).

    manage.py ops_retention --class routine --before 2026-06-01                 (counts only)
    manage.py ops_retention --class routine --before 2026-06-01 --reason "…" --confirm

Without --confirm nothing is deleted. Incidents and bug records are never
purged. See docs/development/OPS_TRACEABILITY.md for the proposed periods.
"""

from django.core.management.base import BaseCommand, CommandError

from linuxlab.ops import lookup, retention, trace
from linuxlab.ops.commands import operator_name, traced_command


class Command(BaseCommand):
    help = "Count or purge operation records older than a cut-off date."

    def add_arguments(self, parser):
        parser.add_argument("--class", dest="record_class", choices=retention.CLASSES, required=True)
        parser.add_argument("--before", required=True, help="cut-off date/time (YYYY-MM-DD)")
        parser.add_argument("--reason", default="")
        parser.add_argument("--confirm", action="store_true", help="actually delete")

    @traced_command(component="ops", action="delete")
    def handle(self, *args, **options):
        try:
            before = lookup.parse_when(options["before"])
        except lookup.LookupProblem as exc:
            raise CommandError(str(exc)) from None
        record_class = options["record_class"]
        trace.annotate(
            object_type="trace",
            scope={"class": record_class, "before": before.isoformat(), "confirm": options["confirm"]},
            reason=options["reason"],
        )
        if not options["confirm"]:
            trace.annotate(action="read")
            count = retention.count_purgeable(record_class, before)
            self.stdout.write(f"{count} bản ghi loại '{record_class}' trước {before:%Y-%m-%d %H:%M %Z} (chưa xoá)")
            return
        try:
            deleted = retention.purge(record_class, before, actor=operator_name(), reason=options["reason"])
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(f"đã xoá {deleted} bản ghi loại '{record_class}'")

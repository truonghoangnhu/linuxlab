"""The one operations lookup, at the command line (ADR-016 section 2).

    manage.py ops_lookup OP-1A2B-3C4D-5E6F          one operation
    manage.py ops_lookup INC-1A2B-3C4D-5E6F         one incident
    manage.py ops_lookup attempt:<uuid>             everything about one object
    manage.py ops_lookup <uuid>                     an operation, incident or sync event id
    manage.py ops_lookup --node <uuid> --from 2026-12-07T08:00 --to 2026-12-07T09:00
    manage.py ops_lookup --status new               incidents nobody has triaged
    manage.py ops_lookup catalog [CODE]             the error-code catalog
    manage.py ops_lookup intake                     the incident intake contact shown to people

Start at Central. A code names the Node that issued it, so Central can
always say which Node to ask -- and, once that Node has synced, answers
for the code itself.

Works the same on Central and on a Node, and needs no web server. Times
are stored in UTC and shown in UTC and in the operations time zone.
`--format json` exports the matching operation records. Running a lookup
is itself traced.
"""

import json
import uuid

from django.core.management.base import BaseCommand, CommandError

from linuxlab.ops import lookup, report_text, trace
from linuxlab.ops.commands import traced_command
from linuxlab.ops.models import Incident, OperationRecord


def _uuid(text, what):
    try:
        return uuid.UUID(text)
    except ValueError:
        raise CommandError(f"{what} is not a UUID: {text}") from None


class Command(BaseCommand):
    help = "Look up operations, incidents and sync status by code, object, Node, time or status."

    def add_arguments(self, parser):
        parser.add_argument("reference", nargs="*", help="OP-…, INC-…, type:id, a UUID, or 'catalog [CODE]'")
        parser.add_argument("--node", help="Node id (UUID)")
        parser.add_argument("--event", help="sync event id (UUID)")
        parser.add_argument("--object", dest="object_ref", help="type:id, for example attempt:<uuid>")
        parser.add_argument("--from", dest="since", help="start of the time window")
        parser.add_argument("--to", dest="until", help="end of the time window")
        parser.add_argument("--outcome", choices=OperationRecord.Outcome.values)
        parser.add_argument("--status", choices=Incident.Status.values, help="incident triage status")
        parser.add_argument("--error-code")
        parser.add_argument("--limit", type=int, default=lookup.DEFAULT_LIMIT)
        parser.add_argument("--format", choices=["text", "json"], default="text")

    @traced_command(component="ops", action=OperationRecord.Action.SEARCH)
    def handle(self, *args, **options):
        reference = options["reference"]
        if reference and reference[0] == "catalog":
            trace.annotate(object_type="error_catalog", action=OperationRecord.Action.READ)
            self._write(report_text.render_catalog(reference[1:]))
            return
        if reference == ["intake"]:
            trace.annotate(object_type="incident_intake", action=OperationRecord.Action.READ)
            self._write(report_text.render_intake())
            return
        if len(reference) > 1:
            raise CommandError("give one reference, or use the filters")

        try:
            filters = lookup.filters_for_reference(reference[0]) if reference else lookup.Filters()
            if options["node"]:
                filters.node_id = _uuid(options["node"], "--node")
            if options["event"]:
                filters.event_id = _uuid(options["event"], "--event")
            if options["object_ref"]:
                kind, value = lookup.parse_reference(options["object_ref"])
                if kind != "object":
                    raise CommandError("--object takes type:id")
                filters.object_type, filters.object_id = value
            if options["since"]:
                filters.since = lookup.parse_when(options["since"])
            if options["until"]:
                filters.until = lookup.parse_when(options["until"])
        except lookup.LookupProblem as exc:
            raise CommandError(str(exc)) from None
        filters.outcome = options["outcome"]
        filters.status = options["status"]
        filters.error_code = options["error_code"]
        filters.limit = max(1, options["limit"])
        if not filters.described():
            raise CommandError("give a reference or at least one filter (see --help)")

        picture = lookup.build_picture(filters)
        trace.annotate(
            object_type="trace",
            scope=filters.described(),
            object_count=len(picture.operations) + len(picture.incidents) + len(picture.reports),
        )
        if options["format"] == "json":
            trace.annotate(action=OperationRecord.Action.EXPORT)
            self.stdout.write(json.dumps(lookup.export_rows(picture), indent=2, sort_keys=True))
            return
        self._write(report_text.render(picture))

    def _write(self, lines):
        for line in lines:
            self.stdout.write(line)

"""Node operator surface for exam results (Phase 2 backlog E12; ADR-017
point 8).

    manage.py manage_node_exam_results queue --session <SESSION_UUID>
        Put in the sync Outbox every sealed submission of the session
        that was never queued -- sealed while sync was off or not
        configured on this Node. Results sealed with sync on are queued
        by the seal itself and need nothing.

The command sends nothing: the sync worker (`sync_events`) delivers what
is queued.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.results import ResultsNotQueued, queue_unsent_results
from linuxlab.exam.sessions import get_exam_session
from linuxlab.ops import trace
from linuxlab.ops.commands import traced_command


class Command(BaseCommand):
    help = "Node exam results operator surface: queue."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        queue = subparsers.add_parser("queue")
        queue.add_argument("--session", required=True, help="The exam session's public id.")

    @traced_command(component="exam")
    def handle(self, *args, **options):
        del args
        if not getattr(settings, "LINUXLAB_CAN_CONDUCT_EXAMS", False):
            raise CommandError(
                "this instance does not conduct exams (LINUXLAB_CAN_CONDUCT_EXAMS is off)"
            )
        session = get_exam_session(options["session"])
        if session is None:
            raise CommandError("no exam session with this public id on this Node")
        trace.annotate(object_type="exam_session", object_id=str(session.public_id))
        try:
            queued = queue_unsent_results(session)
        except ResultsNotQueued as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(f"queued {queued} sealed submissions")

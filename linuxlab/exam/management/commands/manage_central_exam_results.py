"""Central operator surface for exam results (Phase 2 backlog E12;
ADR-017 point 8).

    manage.py manage_central_exam_results receive
        Store the exam results Central has received and not stored yet,
        and try again the ones that failed. Central does this by itself
        each time a Node delivers; the command is for after a fault was
        fixed and no Node is due to deliver.

A result that does not match its content hash, or that disagrees with the
copy Central already holds, is never stored: it stays in the sync Inbox,
with the reason, as evidence.
"""

from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.results import can_receive_results, receive_results
from linuxlab.ops.commands import traced_command


class Command(BaseCommand):
    help = "Central exam results operator surface: receive."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        subparsers.add_parser("receive")

    @traced_command(component="exam")
    def handle(self, *args, **options):
        del args, options
        if not can_receive_results():
            raise CommandError(
                "this instance does not receive exam results (LINUXLAB_CAN_PLAN_EXAMS "
                "and LINUXLAB_CAN_RECEIVE_SYNC_EVENTS must both be on)"
            )
        self.stdout.write(f"processed {receive_results()} received exam results")

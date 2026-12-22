"""Central operator surface for exam results (Phase 2 backlog E12;
ADR-017 point 8).

    manage.py manage_central_exam_results receive
        Store the exam results Central has received and not stored yet,
        and try again the ones that failed. Central does this by itself
        each time a Node delivers; the command is for after a fault was
        fixed and no Node is due to deliver.

        It prints how many received results it tried and what became of
        them: stored as a new copy, already held (the same result sent
        again), or not stored -- left `failed` in the sync Inbox with the
        reason. Every result not tried before is tried; results that
        failed before are tried again at most 500 per run, the longest
        waiting first.

A result that does not match its content hash, or that disagrees with the
copy Central already holds, is never stored: it stays in the sync Inbox,
with the reason, as evidence.

    manage.py manage_central_exam_results list --session <SESSION_UUID>
        The results Central holds for one session: submission, candidate
        (by public id -- never a name), Node, score, and whether the
        grading held is the first or a regrade.

    manage.py manage_central_exam_results failed
        The received results Central could not store, each with the
        reason, the longest waiting first.

    manage.py manage_central_exam_results reconcile --dossier <FILE>
        Compare a Node's session dossier (Phase 2 backlog E13) with what
        Central holds: how many submissions the Node sealed, how many
        Central received, which are missing, which conflict, which
        Central holds that the dossier does not, and which were regraded
        on the Node since. The dossier must verify and be signed by a key
        registered for its Node (`manage_sync_node set-dossier-key`).
        A `NOTE:` says what the dossier cannot show; it changes nothing
        in the comparison.
        Fails with a non-zero exit unless the two agree.

The three read only: no copy, no Inbox row and nothing of the dossier is
stored or changed.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.dossier_reader import DossierError, read_dossier
from linuxlab.exam.reconciliation import (
    failed_result_events,
    received_results,
    reconcile_dossier,
)
from linuxlab.exam.results import can_receive_results, receive_results
from linuxlab.ops.commands import traced_command


class Command(BaseCommand):
    help = "Central exam results operator surface: receive, list, failed, reconcile."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        subparsers.add_parser("receive")
        listing = subparsers.add_parser("list")
        listing.add_argument("--session", required=True, help="The exam session's public id.")
        subparsers.add_parser("failed")
        reconcile = subparsers.add_parser("reconcile")
        reconcile.add_argument("--dossier", required=True, help="The Node's dossier file.")

    @traced_command(component="exam")
    def handle(self, *args, **options):
        del args
        if not can_receive_results():
            raise CommandError(
                "this instance does not receive exam results (LINUXLAB_CAN_PLAN_EXAMS "
                "and LINUXLAB_CAN_RECEIVE_SYNC_EVENTS must both be on)"
            )
        action = options["action"]
        if action == "list":
            self._list(options["session"])
        elif action == "failed":
            self._failed()
        elif action == "reconcile":
            self._reconcile(options["dossier"])
        else:
            summary = receive_results()
            self.stdout.write(
                f"tried {summary.tried} received exam results: {summary.stored} stored, "
                f"{summary.already_held} already held, {summary.not_stored} not stored"
            )

    def _list(self, session):
        rows = received_results(session)
        for row in rows:
            self.stdout.write(
                f"submission {row['submission_public_id']} candidate {row['candidate_public_id']} "
                f"node {row['source_node_id']} score {row['score']}/{row['max_score']} "
                f"grading {row['grading_number']} ({row['grading_kind']}) "
                f"sealed {row['sealed_how']} {row['sealed_at'].isoformat()} "
                f"received {row['received_at'].isoformat()}"
            )
        count = len(rows)
        self.stdout.write(f"{count} result{'s' if count != 1 else ''} held for this session")

    def _failed(self):
        events = failed_result_events()
        for event in events:
            tried = event["last_processing_attempt_at"]
            self.stdout.write(
                f"event {event['event_id']} submission {event['aggregate_public_id']} "
                f"node {event['source_node_id']} received {event['received_at'].isoformat()} "
                f"last tried {tried.isoformat() if tried else 'never'}: "
                f"{event['processing_error']}"
            )
        count = len(events)
        self.stdout.write(f"{count} received exam result{'s' if count != 1 else ''} not stored")

    def _reconcile(self, dossier_path):
        path = Path(dossier_path)
        try:
            dossier = read_dossier(path.read_bytes())
        except OSError as exc:
            raise CommandError(f"cannot read {path}: {exc.strerror}") from None
        except DossierError as exc:
            raise CommandError(str(exc)) from None
        report = reconcile_dossier(dossier)
        write = self.stdout.write
        write(f"session: {report.session_public_id}")
        write(f"node: {report.node_id}")
        write(f"signed by: {report.verification.key_fingerprint}")
        if report.key_state is None:
            write("NOT signed by a key registered for this Node")
        else:
            write(f"signed by a key registered for this Node ({report.key_state})")
        for note in report.verification.notes:
            write(f"NOTE: {note}")
        for problem in report.verification.problems:
            write(f"PROBLEM: {problem}")
        if not report.compared:
            write("the dossier does not verify: nothing was compared")
            raise CommandError("the dossier and Central do not agree")
        counts = report.counts
        write(f"sealed on the Node: {counts['sealed']}")
        write(f"received by Central: {counts['received']}")
        write(
            f"matched: {counts['matched']}, missing: {counts['missing']}, "
            f"conflicting: {counts['conflicting']}, only on Central: {counts['only_on_central']}"
        )
        for row in report.rows:
            who = f"candidate {row['candidate_number']}"
            if row["status"] == "missing":
                write(f"MISSING: {who}: submission {row['submission_public_id']}")
            for reason in row["reasons"]:
                write(f"CONFLICT: {who}: {reason}")
            if row["regraded_on_node"]:
                write(
                    f"REGRADED: {who}: the Node's grading in force is {row['node_grading']} "
                    f"({row['node_score']}); Central holds grading {row['central_grading']} "
                    f"({row['central_score']})"
                )
        for extra in report.only_on_central:
            write(
                f"ONLY ON CENTRAL: submission {extra['submission_public_id']} "
                f"from node {extra['source_node_id']}"
            )
        for event in report.failed_events:
            write(
                f"NOT STORED: event {event['event_id']} about submission "
                f"{event['aggregate_public_id']}: {event['processing_error']}"
            )
        if not report.agrees:
            raise CommandError("the dossier and Central do not agree")
        write(self.style.SUCCESS("OK: the dossier and Central agree"))

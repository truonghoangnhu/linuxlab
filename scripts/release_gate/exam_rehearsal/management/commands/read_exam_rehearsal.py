"""The Node, in the exam acceptance run (Phase 2 backlog E14): what the
Node's database holds about the session, as one JSON object -- the data
D1 to D9 of docs/plans/Phase2-Exam-Requirements.md section 4.2. The
acceptance case is judged on this and on the dossier, not on what a page
shows. Changes nothing.

`--try-to-change-the-log` also tries to change and to delete events of the
session through the ORM and reports each way that was NOT refused.
"""

import json

from django.core.management.base import BaseCommand
from django.db import transaction

from linuxlab.exam.events import event_record, verify_event_chain
from linuxlab.exam.models import (
    ExamAttempt,
    ExamCandidate,
    ExamEvent,
    ExamGrading,
    ExamResponse,
    ExamSubmission,
)
from linuxlab.exam.responses import verify_response_chain
from linuxlab.exam.sessions import get_exam_session
from linuxlab.exam.submissions import verify_submission


def _attempt(attempt):
    return {
        "public_id": str(attempt.public_id),
        "variant": attempt.variant,
        "state": attempt.state,
        "end_reason": attempt.end_reason,
        "started_at": attempt.started_at.isoformat() if attempt.started_at else None,
        "deadline": attempt.deadline.isoformat() if attempt.deadline else None,
        "responses": [
            {
                "sequence": response.sequence,
                "question": str(response.question_public_id),
                "value": response.value,
                "received_at": response.received_at.isoformat(),
                "chain_hash": response.chain_hash,
            }
            for response in ExamResponse.objects.filter(attempt=attempt).order_by("sequence")
        ],
        "response_chain_problems": verify_response_chain(attempt),
        "submissions": [
            {
                "public_id": str(submission.public_id),
                "content_hash": submission.content_hash,
                "answers": submission.payload["answers"],
                "problems": verify_submission(submission),
                "scores": [
                    str(score)
                    for score in ExamGrading.objects.filter(submission=submission)
                    .order_by("number")
                    .values_list("score", flat=True)
                ],
            }
            for submission in ExamSubmission.objects.filter(attempt=attempt)
        ],
    }


def _ways_not_refused(session):
    events = ExamEvent.objects.filter(session=session)
    event = events.order_by("sequence").first()
    ways = {
        "event.save": event.save,
        "event.delete": event.delete,
        "events.update": lambda: events.update(reason="khác"),
        "events.delete": events.delete,
    }
    not_refused = []
    for name, way in ways.items():
        with transaction.atomic():
            try:
                way()
            except ValueError:
                pass
            else:
                not_refused.append(name)
            transaction.set_rollback(True)
    return not_refused


class Command(BaseCommand):
    help = "Print what the Node holds about the session of the exam acceptance run."

    def add_arguments(self, parser):
        parser.add_argument("--session", required=True)
        parser.add_argument("--try-to-change-the-log", action="store_true")

    def handle(self, *args, **options):
        del args
        session = get_exam_session(options["session"])
        state = {
            "session_state": session.state,
            "exam_version": session.exam_version.content_hash,
            "candidates": {
                candidate.candidate_number: {
                    "public_id": str(candidate.public_id),
                    "workstation": candidate.workstation,
                    "last_seen_at": (
                        candidate.last_seen_at.isoformat() if candidate.last_seen_at else None
                    ),
                    "attempts": [
                        _attempt(attempt)
                        for attempt in ExamAttempt.objects.filter(candidate=candidate)
                    ],
                }
                for candidate in ExamCandidate.objects.filter(session=session)
            },
            "events": [
                event_record(session.public_id, event)
                for event in ExamEvent.objects.filter(session=session).order_by("sequence")
            ],
            "event_chain_problems": verify_event_chain(session),
        }
        if options["try_to_change_the_log"]:
            state["log_changes_not_refused"] = _ways_not_refused(session)
        self.stdout.write(json.dumps(state))

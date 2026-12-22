"""Central, in the exam acceptance run (Phase 2 backlog E14): the teacher
prepares the session of the acceptance case. LinuxLab has no planning
screen yet, so this calls the public service functions such a screen
would call. All data is synthetic.

Prints one JSON object with what is handed out on paper (the access codes)
and the answer key, which the driver needs to know the right score.
"""

import json

from django.core.management.base import BaseCommand

from linuxlab.assessment.blueprints import create_blueprint
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    QUESTION_LEVELS,
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.exam.access import issue_access_codes
from linuxlab.exam.services import create_exam, freeze_exam_version
from linuxlab.exam.sessions import (
    assign_session_staff,
    create_exam_session,
    import_roster,
)
from linuxlab.exam.staff import issue_staff_code
from linuxlab.identity.models import Account, RoleAssignment
from linuxlab.identity.services import assign_role

TEACHER = "gv-01"
_QUESTIONS_PER_LEVEL = 5
_OPTIONS = [{"id": letter, "text": f"phương án {letter}"} for letter in "abcd"]
_ROSTER = (
    "candidate_number,display_name,group_label\n"
    "HS-017,Nguyễn Văn Thử,10A1\n"
    "HS-018,Trần Thị Nghiệm,10A1\n"
)


def _paper():
    """20 questions worth half a point each, 45 minutes."""
    registry = build_default_question_registry()
    key = {}
    for level in QUESTION_LEVELS:
        for _ in range(_QUESTIONS_PER_LEVEL):
            number = len(key) + 1
            correct = "abcd"[number % 4]
            question = create_question(name=f"q{number}")
            version = create_question_version(
                question,
                "single_choice",
                {"prompt": f"Câu hỏi số {number}?", "options": _OPTIONS},
                {"correct_option_id": correct},
                {"max_score": 1},
                classification={"subject": "Tin học", "grade": "10", "topic": "T", "level": level},
            )
            publish_question_version(version, registry)
            key[str(question.public_id)] = correct
    blueprint = create_blueprint(
        name="Ma trận giữa kỳ",
        subject="Tin học",
        grade="10",
        cells=[
            {"topic": "T", "level": level, "count": _QUESTIONS_PER_LEVEL, "points_each": "0.5"}
            for level in QUESTION_LEVELS
        ],
    )
    exam_version = freeze_exam_version(
        create_exam(name="Kiểm tra giữa kỳ I"),
        blueprint_public_id=blueprint.public_id,
        duration_minutes=45,
    )
    return exam_version, key


class Command(BaseCommand):
    help = "Prepare the session of the exam acceptance run on Central."

    def handle(self, *args, **options):
        del args, options
        exam_version, key = _paper()
        teacher = Account.objects.create_user(username=TEACHER)
        assign_role(account=teacher, role=RoleAssignment.Role.INSTRUCTOR, context=None)
        invigilator = Account.objects.create_user(
            username="gt-01", last_name="Phạm", first_name="Giám Thị"
        )
        session = create_exam_session(
            exam_version=exam_version, name="Ca nghiệm thu", actor=teacher
        )
        import_roster(session, _ROSTER, actor=teacher)
        assign_session_staff(
            session, invigilator, RoleAssignment.Role.EXAM_INVIGILATOR, actor=teacher
        )
        candidate_codes = {
            candidate.candidate_number: code
            for candidate, code in issue_access_codes(session, actor=teacher)
        }
        self.stdout.write(
            json.dumps(
                {
                    "session": str(session.public_id),
                    "teacher": TEACHER,
                    "invigilator": str(invigilator.public_id),
                    "staff_code": issue_staff_code(session, invigilator, actor=teacher),
                    "candidate_codes": candidate_codes,
                    "answer_key": key,
                }
            )
        )

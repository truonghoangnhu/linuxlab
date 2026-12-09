"""Pilot lesson authoring script (Central profile only).

Run on Central, once per lesson:

    DJANGO_SETTINGS_MODULE=linuxlab.settings.central \
        .venv/bin/python manage.py shell < docs/pilot/author_pilot_lesson.py

Phase 1 has no admin screen for assessment Questions or
ActivityDefinitions (docs/operator/central.md, "Known Phase 1
limitation"), so this script calls the same public service functions a
future authoring UI would call: it creates and publishes the questions,
one assessment Activity that references them, and a
LearningPath / Module / Lesson that references that Activity. It does
NOT publish the learning path or build a package -- those are the
operator commands `manage_central_package publish` and `build`.

The answer keys below stay on Central (and inside the signed package's
server-side data on the Node); they are never rendered to a learner
browser. All content is fictional practice material -- no real student
data is involved.

Running the script again creates a second, separate lesson; it never
edits an already published version.
"""

from django.conf import settings
from wagtail.coreutils import get_supported_content_language_variant
from wagtail.models import Locale, Page
from wagtail.rich_text import RichText

from linuxlab.activities.default_registry import build_default_activity_registry
from linuxlab.activities.services import (
    create_activity_definition,
    create_activity_version,
    publish_activity_version,
)
from linuxlab.assessment.default_registry import build_default_question_registry
from linuxlab.assessment.services import (
    create_question,
    create_question_version,
    publish_question_version,
)
from linuxlab.content.models import LearningPathPage, LessonPage, ModulePage

PATH_TITLE = "Pilot — Làm quen dòng lệnh Linux"
MODULE_TITLE = "Bài 1 — Thư mục và tệp"
LESSON_TITLE = "Di chuyển và xem nội dung thư mục"

# (prompt, [(option id, option text), ...], correct option id)
QUESTIONS = [
    (
        "Lệnh nào in ra đường dẫn của thư mục hiện tại?",
        [("a", "ls"), ("b", "pwd"), ("c", "cd"), ("d", "echo")],
        "b",
    ),
    (
        "Lệnh nào liệt kê các tệp trong thư mục hiện tại?",
        [("a", "ls"), ("b", "pwd"), ("c", "mkdir"), ("d", "rm")],
        "a",
    ),
    (
        "Lệnh «cd ..» làm gì?",
        [
            ("a", "Xoá thư mục hiện tại"),
            ("b", "Chuyển về thư mục gốc /"),
            ("c", "Chuyển lên thư mục cha"),
            ("d", "Tạo thư mục mới tên «..»"),
        ],
        "c",
    ),
    (
        "Lệnh nào tạo một thư mục mới tên «baitap»?",
        [("a", "touch baitap"), ("b", "cd baitap"), ("c", "ls baitap"), ("d", "mkdir baitap")],
        "d",
    ),
    (
        "Ký hiệu «~» trong đường dẫn có nghĩa là gì?",
        [
            ("a", "Thư mục nhà của người dùng"),
            ("b", "Thư mục gốc của hệ thống"),
            ("c", "Thư mục hiện tại"),
            ("d", "Thư mục tạm"),
        ],
        "a",
    ),
]

question_registry = build_default_question_registry()
activity_registry = build_default_activity_registry()

question_refs = []
for index, (prompt, options, correct_option_id) in enumerate(QUESTIONS, start=1):
    question = create_question(name=f"Pilot Q{index}")
    version = create_question_version(
        question,
        type_key="single_choice",
        content={"prompt": prompt, "options": [{"id": oid, "text": text} for oid, text in options]},
        answer_key={"correct_option_id": correct_option_id},
        scoring={"max_score": 1},
    )
    published = publish_question_version(version, question_registry)
    question_refs.append(
        {
            "question_public_id": str(published.question.public_id),
            "question_version": published.version,
        }
    )

definition = create_activity_definition(name="Pilot quiz — Thư mục và tệp", type_key="assessment")
activity_version = create_activity_version(definition, config={"questions": question_refs})
published_activity = publish_activity_version(activity_version, activity_registry)

Locale.objects.get_or_create(
    language_code=get_supported_content_language_variant(settings.LANGUAGE_CODE)
)
root = Page.get_first_root_node()
if root is None:
    root = Page.add_root(instance=Page(title="Root", slug="root"))

path = LearningPathPage(title=PATH_TITLE)
root.add_child(instance=path)
module = ModulePage(title=MODULE_TITLE)
path.add_child(instance=module)
lesson = LessonPage(title=LESSON_TITLE)
lesson.body = [
    ("heading", "Bạn đang ở đâu?"),
    (
        "text",
        RichText(
            "<p>Trong Linux, mọi tệp nằm trong một cây thư mục bắt đầu từ «/». "
            "Lệnh pwd cho biết bạn đang đứng ở thư mục nào, ls liệt kê nội dung "
            "thư mục đó, còn cd dùng để di chuyển.</p>"
        ),
    ),
    ("command", {"command": "pwd", "expected_output": "/home/hocsinh"}),
    ("command", {"command": "ls", "expected_output": "baitap  tailieu"}),
    (
        "activity",
        {
            "activity_public_id": str(definition.public_id),
            "activity_version": published_activity.version,
        },
    ),
]
module.add_child(instance=lesson)

print(f"LEARNING_PATH_PUBLIC_ID: {path.public_id}")
print(f"ACTIVITY_PUBLIC_ID: {definition.public_id}")
print(f"ACTIVITY_VERSION: {published_activity.version}")
print(f"QUESTIONS: {len(question_refs)}")

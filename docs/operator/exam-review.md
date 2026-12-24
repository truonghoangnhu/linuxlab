# Writing and approving questions and papers

A question and a paper can go through a review on Central before anyone
sits them: one person writes, another approves, and every step is
recorded (backlog E15, requirement R05). There is no screen for this yet;
the steps are management commands on the Central host.

```
draft → in_review → approved
                  → returned (final: the correction is a new version)
```

## Who may do what

| Role, assigned globally | Questions | Papers |
| --- | --- | --- |
| Content Editor | writes, submits | |
| Instructor (teacher) | writes, submits | draws, submits |
| Exam Supervisor (school leader) | approves, returns | approves, returns |

- **Nobody approves or returns a version they wrote or submitted**, even
  when they hold both roles.
- The role must be a global assignment. An Exam Supervisor of one session
  approves nothing in the bank.
- `--actor` names the account a step is recorded under. The command does
  not ask for a password: whoever may run commands on the Central host can
  name any account, so keep that access to the operator, and check who
  asked for the step.

No screen assigns global roles yet. The operator does it once per person:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py shell -c \
  "from linuxlab.identity.services import assign_role, get_account_by_username; \
   assign_role(account=get_account_by_username('lanh-dao'), role='exam_supervisor', context=None)"
```

The role values are `content_editor`, `instructor` and `exam_supervisor`.

## A question

One question is one JSON file in UTF-8, with exactly these fields
(`classification` may be left out, but a blueprint finds a question only by
its classification):

```json
{
  "name": "Liệt kê tệp",
  "type_key": "single_choice",
  "content": {
    "prompt": "Lệnh nào liệt kê tệp?",
    "options": [{"id": "a", "text": "ls"}, {"id": "b", "text": "rm"}]
  },
  "answer_key": {"correct_option_id": "a"},
  "scoring": {"max_score": 1},
  "classification": {
    "subject": "Tin học", "grade": "10", "topic": "Tệp", "level": "recognition"
  }
}
```

The file holds the answer key: keep it out of shared folders and delete it
once the question is stored. The levels are `recognition`,
`comprehension`, `application` and `high_application`.

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_question_review create --file q.json --actor soan
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_question_review submit --question <uuid> --version 1 --actor soan
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_question_review list --actor duyet
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_question_review show --question <uuid> --version 1 --actor duyet
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_question_review approve --question <uuid> --version 1 --actor duyet
```

`create` prints the question's UUID and version. `show` prints the
question **with its answer key** and the steps so far. `approve` publishes
the version: from then on papers are drawn from it.

To send a version back, use `return` in place of `approve`, with
`--reason "..."`. The author then writes the correction as the next
version of the same question: `create --question <uuid> --file q.json`,
with a file that has no `name`.

`this version was changed after it was submitted`: somebody wrote to the
stored draft by other means. Return it.

## A paper

The exam and its blueprint exist already. The teacher draws a paper from
the approved bank and submits it; the school leader approves it:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_review draw --exam <uuid> --blueprint <uuid> --duration-minutes 45 --actor giao-vien
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_review submit --exam <uuid> --version 1 --actor giao-vien
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_review show --exam <uuid> --version 1 --actor lanh-dao
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_review approve --exam <uuid> --version 1 --actor lanh-dao
```

- A paper is approved only when every question in it was approved. `show`
  marks the others `NOT APPROVED`.
- A session cannot be planned on a paper that is a draft, in review or
  returned, and such a paper is not built into a package.
- A returned paper is final. Draw again: that is the next version.

## What stays outside the review

Questions published and papers frozen directly by the service functions
(learning quizzes, content that existed before this version) have no
review state and are never shown as approved. A `mock` session may still
sit such a paper. A `graded` session may not; graded sessions are refused
in this version anyway, and an approval does not change that (see
[exam-packages.md](exam-packages.md)).

The record is append-only through LinuxLab. It is part of the Central
database and of its backup; it does not travel to a Node and is not in the
session dossier. A database administrator on Central can alter it.

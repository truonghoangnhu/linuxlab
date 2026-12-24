# Question types

The question types a question can be written in, for an exam paper and for
a learning quiz alike. A question version has three parts: its
**content** (what a learner sees), its **answer key** and its **scoring**.
The last two never leave the server: no page, no paper and no save answer
carries them.

Each part is a fixed list of fields. A field that is not in the table, or
a missing one, is refused when the version is published.

| `type_key` | Content | Answer key | Scoring |
| --- | --- | --- | --- |
| `single_choice` | `prompt`, `options` | `correct_option_id` | `max_score` |
| `multiple_choice` | `prompt`, `options` | `correct_option_ids`: one or more | `max_score` |
| `true_false` | `prompt`: the statement | `correct_value`: `true` or `false` | `max_score` |
| `true_false_four` | `prompt`, `statements`: exactly four | `correct_values`: `true` or `false` for each statement id | `max_score`, `score_by_right_statements` |
| `short_answer` | `prompt` | `accepted_answers`: one or more texts | `max_score`, `case_sensitive` |
| `numeric` | `prompt` | `value`, `tolerance`: decimal numbers in text | `max_score` |

`options` and `statements` are lists of `{"id": …, "text": …}`. Their
order differs from candidate to candidate on an exam paper, so a text
must not refer to another by its position ("both A and B").

`max_score` is a whole number. On an exam paper the points of a question
come from the blueprint, and an answer earns them in the proportion
score / `max_score`. In a learning quiz the scores are added as they are.

## How each type is graded

- **`multiple_choice`** — right only with exactly the correct options;
  anything else earns 0: no part marks, no negative marks, and the order
  of ticking does not matter. The exam page and the quiz page both say to
  pick every correct option and that only the exact set earns the points;
  neither says how many there are.
- **`true_false_four`** — the score depends on how many of the four
  statements are right. `score_by_right_statements` is the scale: five
  whole numbers for 0, 1, 2, 3 and 4 right statements, from 0 up to
  `max_score`. A statement left open is not right. The scale of the
  national graduation exam (0.1, 0.25, 0.5 and 1 point) is

  ```json
  {"max_score": 20, "score_by_right_statements": [0, 2, 5, 10, 20]}
  ```

  and all or nothing is `{"max_score": 1, "score_by_right_statements": [0, 0, 0, 0, 1]}`.
- **`short_answer`** — right when it equals one of the accepted answers.
  Spaces at the ends and repeated spaces do not count, nor does the way
  an accented letter is composed; accents themselves do. Case counts only
  with `"case_sensitive": true`, which is the setting for a Linux
  command. An answer is one line of at most 500 characters. List every
  wording that should be accepted: a wording found after the exam is
  added by publishing a corrected version and regrading.
- **`numeric`** — right when it is within `tolerance` of `value`, both
  ends included (`"tolerance": "0"` for an exact number). A comma and a
  point are both the decimal mark, so `1.000` and `1,000` are one, not
  one thousand, and one thousand is written `1000`. A number with both
  marks (`1.000,50`, `1,000.50`) is not a number. The exam page and the
  quiz page both say so, with examples. Up to 15 digits before the mark
  and 10 after it.

An essay is not among them: it needs marking by hand.

## On the exam page

Typed answers are saved when the candidate leaves the field and 1.5
seconds after they stop typing. Text that is not a number in a `numeric`
question is not saved; the page says so beside the question and again when
the candidate hands in, and the last number saved stays the answer. A
text field that was emptied, or a `multiple_choice` question with every
box unticked, counts as answered and earns 0.

The line at the top of the paper says where saving stands as a whole. It
says “Mọi câu trả lời đã được lưu.” only when nothing is being typed,
nothing waits to be sent or is on its way, and the Node refused nothing.
Otherwise it says what is open: “Đang nhập câu trả lời…”, “Đang lưu…”,
“Chưa nối được tới máy chủ … N câu trả lời đang chờ kết nối để lưu”, and
“Có N câu trả lời chưa lưu được” for answers the Node refused.

## On the quiz page

A learning quiz is sent in one piece when the learner presses Submit, so
nothing is saved on the way. Text that is not a number in a `numeric`
question is graded as a wrong answer; the page says so.

## Before the first exam with a new type

**Upgrade Central first, then the Nodes.** The results of a paper with
only single-choice answers travel as version 1 of
`exam.submission.sealed`, any other as version 2 (see
[exam-results.md](exam-results.md)). A Central that knows only version 1
rejects a version 2 result, which then stops on the Node as a
`dead_letter`. The Nodes must be upgraded before they import a package
that holds a question of a new type.

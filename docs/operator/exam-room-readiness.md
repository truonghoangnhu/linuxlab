# In the exam room: the check of the machine, the device trial, asking for help

What a candidate's page does between sign-in and the paper, what the
invigilator sees of it, and what to do when a machine is not fit. All of
it happens on the Node, with or without Internet.

After signing in ([exam-packages.md](exam-packages.md) covers how the
session got to the Node), a candidate's page goes through three steps:

1. **The check of the machine.** The paper is not given to a machine that
   has not passed it.
2. **The device trial**, while waiting for the paper: the candidate tries
   mouse and keyboard. It earns nothing and holds nothing up.
3. **The paper**, once the invigilator has released it.

From sign-in until the attempt ends, the page carries the button
**“Cần trợ giúp”**.

## The check of the machine

The page measures the machine it runs on and reports four things to the
Node. The Node decides, by its own limits:

| Condition | What is measured | Limit |
| --- | --- | --- |
| Browser | whether the browser has what the exam page saves answers with (`fetch`, `crypto.getRandomValues`, `Promise`) | all three |
| Screen | the size of the screen as the browser reports it | at least 1024×720 |
| Connection | how long the Node takes to answer the machine, best of three asks | at most 1000 ms |
| Clock | how far the machine's clock is from the Node's | at most 300 seconds |

A machine that meets all four goes on by itself; the candidate notices
little more than a line “Đang kiểm tra máy…”. A machine that misses one is
told which, with what was measured and what is asked for — for example
“Màn hình 800×600 nhỏ hơn mức tối thiểu 1024×720.” — and gets no paper:
no question is on that page. The candidate can press **“Kiểm tra lại”**
after the cause is put right, or **“Cần trợ giúp”**.

On the invigilator's screen the column **“Kiểm tra máy”** says “Đạt”,
“Không đạt: …” with the conditions missed, or “Chưa kiểm tra” for a
candidate who is signed in on a machine that has not reported yet (a page
that is not open, or a browser with JavaScript switched off).

Things to know:

- **Each sign-in is checked once.** A candidate who is allowed to change
  machines (“Cho đổi máy”) signs in on the other machine, and that machine
  is checked before it shows the paper. A page that is reloaded, or a
  machine that comes back after a power cut with the same sign-in, is not
  checked again.
- **A candidate who signs in after the paper is out is checked first.**
  The check takes a second or two of their time on a fit machine. On a
  machine that is not fit the time runs on while it is put right: move the
  candidate to another machine and use “Bù giờ” for the time lost, with
  the reason.
- **The screen size is the one the browser reports**, in the browser's own
  pixels. Display scaling of the desktop makes it smaller than the
  panel's resolution: a 1366×768 panel at 150 % scaling reports about
  911×512 and fails. Set scaling to 100 % on exam machines.
- **The machine's clock never counts exam time** — only the Node's clock
  does. A machine whose clock is far off is still stopped here, because
  such a machine usually has other faults too (TLS certificates that seem
  expired or not yet valid, for one). Set its clock and press “Kiểm tra
  lại”.
- **The check finds a machine that is unfit; it is not a protection
  against a candidate.** The numbers come from the page itself, and
  someone who sets out to send other numbers can. What protects a session
  is the invigilator and the session's protection level.

The limits are the settings `LINUXLAB_EXAM_DEVICE_MIN_SCREEN_WIDTH`,
`LINUXLAB_EXAM_DEVICE_MIN_SCREEN_HEIGHT`,
`LINUXLAB_EXAM_DEVICE_MAX_ROUND_TRIP_MS` and
`LINUXLAB_EXAM_DEVICE_MAX_CLOCK_SKEW_SECONDS` in
`linuxlab/settings/base.py`. Like the other `LINUXLAB_EXAM_*` values they
are part of the release, not environment variables.

## The device trial

While the candidate waits for the paper, the page offers a short trial,
marked as not counting (“Bài thử này không tính điểm”):

1. click the button that says **C** (the mouse);
2. type `Linux 2026` into a field (letters, a capital, digits, the space
   bar);
3. press Enter, the space bar, Backspace, Tab and the four arrow keys, one
   after another, in a box that crosses each one out as it is pressed.

When all three are done the page tells the Node, and the column
**“Bài thử thiết bị”** of the invigilator's screen shows “Đã thử xong
lúc …” for that candidate. The trial asks nothing about the paper and is not part of
the attempt, its answers or its grading.

The trial exists only before the paper. It is not compulsory: a candidate
who has not finished it when the paper is released gets the paper all the
same, and their row simply does not say “Đã thử xong”. A candidate who
cannot do a step presses “Cần trợ giúp”.

## A candidate asks for help

**“Cần trợ giúp”** is on the candidate's page while the machine is being
checked, while waiting, while working and during a pause. One press is
the whole request — there is nothing to type. The page answers “Em đã báo
cần trợ giúp. Hãy ngồi tại chỗ, giám thị sẽ tới.”

The invigilator's screen asks the Node for the board every three seconds,
so within that time the candidate's row shows **“Cần trợ giúp từ
HH:MM:SS”** in the column “Trợ giúp”. It stays until an invigilator of
the session has seen to the candidate and closes it: choose the
candidate under “Lệnh cho một thí sinh” and press **“Đã trợ giúp xong”**.
No reason is asked for.

- Pressing again while a request is open adds nothing. After it has been
  closed the candidate can ask again.
- Asking for help changes nothing about the attempt: the time runs on.
  Pausing, extra time and a change of machine remain the invigilator's own
  commands, each with its reason.
- A request that is still open when the attempt ends stays on the board
  until it is closed.
- A machine that cannot reach the Node cannot send the request either; the
  page then says so and tells the candidate to raise a hand. The same
  machine shows as “Mất liên lạc” on the board while its paper is out.

## What is in the event log

Each of these is an entry of the session's event log, with the candidate,
the workstation label and the time, and so is part of the session's
dossier ([exam-dossier.md](exam-dossier.md)). “Lịch sử xử lý” of a
candidate on the invigilator's screen shows them in words.

| Action | Written when | Details |
| --- | --- | --- |
| `client.device_checked` | a machine reported and the Node decided — every time, passed or not | `passed`, `problems`, `screen`, `round_trip_ms`, `clock_skew_seconds`, `missing_features` |
| `client.device_trial_completed` | a candidate finished the trial | — |
| `candidate.help_requested` | a candidate pressed “Cần trợ giúp” with no request open | — |
| `candidate.help_resolved` | an invigilator pressed “Đã trợ giúp xong” | the invigilator and their role |

A report that is not a report — other fields, values that are not whole
numbers, numbers out of any range — is refused and not written: the page
does not get to put text of its own into the log.

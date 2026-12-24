"""Which step a candidate's page is at before and beside the paper
(Phase 2 backlog E17; requirements R15, R16, R26): the check of the
machine, the trial of mouse and keyboard, and the button to ask for help.

The server-side session of a sign-in remembers two things about the
machine the sign-in was made on: that it passed its check, and that the
trial was completed on it. A sign-in on another machine is another
server-side session, and starts without either -- so each machine a
candidate sits at is checked before it is given the paper.
"""

from django.urls import reverse

from linuxlab.exam.help_requests import help_is_open
from linuxlab.exam.models import ExamAttempt

CHECK_PASSED = "device_check_passed"
TRIAL_DONE = "device_trial_done"

# The states of an attempt in which the page is the check of the machine
# until the machine has passed it. A paused attempt shows no paper.
_NEEDS_A_CHECKED_MACHINE = (ExamAttempt.State.WAITING, ExamAttempt.State.IN_PROGRESS)


def machine_checked(sign_in):
    """Whether the machine of this sign-in passed its check (R15).
    `sign_in` is what the server-side session holds of the sign-in."""
    return isinstance(sign_in, dict) and sign_in.get(CHECK_PASSED) is True


def trial_done(sign_in):
    """Whether the trial of mouse and keyboard was completed on the
    machine of this sign-in (R16)."""
    return isinstance(sign_in, dict) and sign_in.get(TRIAL_DONE) is True


def readiness_context(sign_in, session, candidate, attempt):
    """What the candidate's page needs to know of the three, for its
    template: always "needs_check" -- True while the page is the check
    and must not show the paper; "help_url" and "help_open" until the
    attempt has ended; "device_check_url" with the check; "trial_done"
    and "device_trial_url" while a checked machine waits for the paper.
    """
    address = {"session_public_id": session.public_id}
    context = {"needs_check": False}
    if attempt.state != ExamAttempt.State.ENDED:
        context["help_url"] = reverse("exam-session-help", kwargs=address)
        context["help_open"] = help_is_open(candidate)
    if attempt.state in _NEEDS_A_CHECKED_MACHINE and not machine_checked(sign_in):
        context["needs_check"] = True
        context["device_check_url"] = reverse("exam-session-device-check", kwargs=address)
    elif attempt.state == ExamAttempt.State.WAITING:
        context["trial_done"] = trial_done(sign_in)
        context["device_trial_url"] = reverse("exam-session-device-trial", kwargs=address)
    return context

"""Is a candidate's machine fit for the paper, and do its mouse and
keyboard work (Phase 2 backlog E17; requirements R15, R16).

The check: the candidate's page measures the machine -- what the browser
can do, the size of the screen, how long the Node takes to answer, what
the machine's clock says -- and reports the numbers. The Node decides
from them, by the limits of its settings, writes the result to the
session's event log and says which conditions were missed. The page that
serves the paper asks for a passed check of the machine the candidate
sits at (linuxlab.exam.views).

The trial: before the paper the candidate tries mouse and keyboard on
tasks that earn nothing. The Node only notes that it was completed.

Both rest on what the page reports. They find a machine that is unfit;
they are not a protection against a candidate (ADR-020 point 2).
"""

from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from linuxlab.exam.events import record_event
from linuxlab.exam.models import ExamAttempt, ExamEvent, ExamSession

CHECKED_ACTION = "client.device_checked"
TRIAL_ACTION = "client.device_trial_completed"

# What the exam page needs of a browser, by the names the page reports
# them under: fetch() for saving, crypto.getRandomValues() for the
# identifier of each save, Promise for the order of both.
REQUIRED_FEATURES = ("fetch", "crypto", "promise")

PROBLEM_BROWSER = "browser"
PROBLEM_SCREEN = "screen"
PROBLEM_CONNECTION = "connection"
PROBLEM_CLOCK = "clock"

_FIELDS = frozenset(
    {"screen_width", "screen_height", "round_trip_ms", "client_time_ms", "features"}
)
# The largest values a report may hold: beyond them it is not a measurement.
_MAX_PIXELS = 100_000
_MAX_ROUND_TRIP_MS = 3_600_000
_MAX_TIME_MS = 10**14


@dataclass(frozen=True)
class DeviceCheck:
    """The result of one check: whether the machine passed, the
    conditions it missed (PROBLEM_*, in a fixed order), and what was
    measured."""

    passed: bool
    problems: tuple
    screen_width: int
    screen_height: int
    round_trip_ms: int
    clock_skew_seconds: int
    missing_features: tuple


def _number(report, name, largest):
    value = report[name]
    if type(value) is not int or not 0 <= value <= largest:
        raise ValueError(f"report {name} must be a whole number from 0 to {largest}")
    return value


def _measured(report, now):
    """The report as a DeviceCheck; ValueError unless it has exactly the
    fields of a report, each of its kind and within bounds."""
    if not isinstance(report, dict) or set(report) != _FIELDS:
        raise ValueError("report fields mismatch")
    width = _number(report, "screen_width", _MAX_PIXELS)
    height = _number(report, "screen_height", _MAX_PIXELS)
    round_trip_ms = _number(report, "round_trip_ms", _MAX_ROUND_TRIP_MS)
    client_time_ms = _number(report, "client_time_ms", _MAX_TIME_MS)
    features = report["features"]
    if (
        not isinstance(features, dict)
        or set(features) != set(REQUIRED_FEATURES)
        or any(type(value) is not bool for value in features.values())
    ):
        raise ValueError("report features must say true or false for each required feature")
    missing = tuple(name for name in REQUIRED_FEATURES if not features[name])
    skew = abs(round(now.timestamp() - client_time_ms / 1000))

    problems = []
    if missing:
        problems.append(PROBLEM_BROWSER)
    if (
        width < settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_WIDTH
        or height < settings.LINUXLAB_EXAM_DEVICE_MIN_SCREEN_HEIGHT
    ):
        problems.append(PROBLEM_SCREEN)
    if round_trip_ms > settings.LINUXLAB_EXAM_DEVICE_MAX_ROUND_TRIP_MS:
        problems.append(PROBLEM_CONNECTION)
    if skew > settings.LINUXLAB_EXAM_DEVICE_MAX_CLOCK_SKEW_SECONDS:
        problems.append(PROBLEM_CLOCK)
    return DeviceCheck(
        passed=not problems,
        problems=tuple(problems),
        screen_width=width,
        screen_height=height,
        round_trip_ms=round_trip_ms,
        clock_skew_seconds=skew,
        missing_features=missing,
    )


def _attempt_state(candidate):
    return (
        ExamAttempt.objects.filter(candidate=candidate).values_list("state", flat=True).first()
    )


def check_device(candidate, report, *, workstation="", now=None):
    """Decide from the `report` of the candidate's page whether the
    machine is fit, write the result to the event log and return it as a
    DeviceCheck. `report` is {"screen_width", "screen_height" (pixels),
    "round_trip_ms", "client_time_ms" (the machine's clock, milliseconds
    since 1970), "features": {name: bool for REQUIRED_FEATURES}}.

    ValueError, and nothing written, for anything that is not such a
    report. None, and nothing written, once the candidate's attempt has
    ended: there is no paper left to be fit for.
    """
    now = now if now is not None else timezone.now()
    check = _measured(report, now)
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=candidate.session_id)
        if _attempt_state(candidate) in (None, ExamAttempt.State.ENDED):
            return None
        record_event(
            locked_session,
            actor=candidate,
            action=CHECKED_ACTION,
            target=("candidate", candidate.public_id),
            workstation=workstation,
            details={
                "passed": check.passed,
                "problems": list(check.problems),
                "screen": [check.screen_width, check.screen_height],
                "round_trip_ms": check.round_trip_ms,
                "clock_skew_seconds": check.clock_skew_seconds,
                "missing_features": list(check.missing_features),
            },
        )
    return check


def record_device_trial(candidate, *, workstation=""):
    """Note that the candidate completed the trial of mouse and keyboard.
    Returns True when it was written to the event log and False when the
    candidate is not waiting for the paper: the trial is for before the
    paper, and takes no time of it."""
    with transaction.atomic():
        locked_session = ExamSession.objects.select_for_update().get(pk=candidate.session_id)
        if _attempt_state(candidate) != ExamAttempt.State.WAITING:
            return False
        record_event(
            locked_session,
            actor=candidate,
            action=TRIAL_ACTION,
            target=("candidate", candidate.public_id),
            workstation=workstation,
        )
        return True


def device_readiness(session):
    """What the log says about the machine each candidate sits at now:
    candidate public_id -> {"check": "passed" | "failed" | "", "problems":
    [...], "trial_at": when the trial was completed or None}. A sign-in
    starts afresh: it may be another machine."""
    readiness = {}
    events = ExamEvent.objects.filter(
        session=session, action__in=("candidate.signed_in", CHECKED_ACTION, TRIAL_ACTION)
    ).order_by("sequence")
    for candidate, action, details, occurred_at in events.values_list(
        "target_public_id", "action", "details", "occurred_at"
    ):
        if action == "candidate.signed_in":
            readiness[candidate] = {"check": "", "problems": [], "trial_at": None}
            continue
        entry = readiness.setdefault(candidate, {"check": "", "problems": [], "trial_at": None})
        if action == CHECKED_ACTION:
            entry["check"] = "passed" if details["passed"] else "failed"
            entry["problems"] = list(details["problems"])
        else:
            entry["trial_at"] = occurred_at
    return readiness

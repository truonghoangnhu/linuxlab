"""The conditions a session is sat under: its purpose and its protection
level (ADR-020 points 4 and 5).

    purpose            mock        a trial; its results are not marks
                       graded      its results count
    protection level   supervised  registered workstations, invigilators
                                   in the room, the signals of ADR-020
                                   point 2
                       kiosk       as above, and every workstation
                                   presents the credential that the
                                   exam-mode profile installs
                                   (linuxlab.exam.kiosk)

Both are set when the session is planned, stored with it, carried to the
Node in its package and stated in its dossier, so that anyone reading a
result knows under which conditions the test ran.

One rule decides which pairs the software accepts, and it is asked at
every door a session goes through: planning, the export for a Node, the
installation on the Node, the opening, and the reading of a dossier.

This module reads no database: the reader of a dossier uses it too.
"""

from linuxlab.exam.models import ExamSession

Purpose = ExamSession.Purpose
ProtectionLevel = ExamSession.ProtectionLevel

# The pairs a session is run under today: a mock, at either level. They
# are written out as pairs so that a level becoming available never opens
# graded sessions by the way. A graded session is refused at every level:
# lifting that takes a later ADR, once the exam-mode profile has been
# tried in a real lab (ADR-020 point 5 and Owner decision 1).
AVAILABLE_CONDITIONS = frozenset(
    {
        (Purpose.MOCK.value, ProtectionLevel.SUPERVISED.value),
        (Purpose.MOCK.value, ProtectionLevel.KIOSK.value),
    }
)

# Plain words for the invigilator screen.
PURPOSE_LABELS = {
    Purpose.MOCK.value: "Thi thử, không lấy điểm",
    Purpose.GRADED.value: "Lấy điểm",
}
PROTECTION_LABELS = {
    ProtectionLevel.SUPERVISED.value: "Có giám thị, không có chế độ thi ở máy trạm (kiosk)",
    ProtectionLevel.KIOSK.value: "Chế độ thi ở máy trạm (kiosk)",
}


class SessionConditionsError(ValueError):
    """The purpose and the protection level are not a pair the software
    plans, carries or opens a session under."""


def conditions_problem(purpose, protection_level):
    """Why no session is run under this purpose at this protection level,
    as text; None when one is."""
    if purpose not in Purpose.values:
        return "the purpose of a session is one of: " + ", ".join(Purpose.values)
    if protection_level not in ProtectionLevel.values:
        return "the protection level of a session is one of: " + ", ".join(ProtectionLevel.values)
    if purpose == Purpose.GRADED and protection_level == ProtectionLevel.SUPERVISED:
        return (
            "a graded session is refused at the supervised protection level: "
            "it waits for the kiosk level (ADR-020 point 5)"
        )
    if (purpose, protection_level) not in AVAILABLE_CONDITIONS:
        return (
            f"a {purpose} session is refused at the {protection_level} protection level: "
            "it waits for a later ADR, after the workstation exam-mode profile has been "
            "tried (ADR-020 point 5)"
        )
    return None


def check_conditions(purpose, protection_level):
    """SessionConditionsError unless a session is run under this pair."""
    problem = conditions_problem(purpose, protection_level)
    if problem is not None:
        raise SessionConditionsError(problem)

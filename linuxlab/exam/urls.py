from django.urls import path

from linuxlab.exam.readiness_views import (
    CandidateDeviceCheckView,
    CandidateDeviceTrialView,
    CandidateHelpView,
)
from linuxlab.exam.staff_views import (
    CandidateHistoryView,
    InvigilatorBoardView,
    InvigilatorCommandView,
    InvigilatorScreenView,
    StaffSignInView,
    StaffSignOutView,
    WorkstationRegisterView,
)
from linuxlab.exam.unlock_views import PackageUnlockView
from linuxlab.exam.views import (
    CandidateHandInView,
    CandidateResponsesView,
    CandidateSessionView,
    CandidateSignalsView,
    CandidateStatusView,
    CheckInView,
)

urlpatterns = [
    path("exam/unlock/", PackageUnlockView.as_view(), name="exam-unlock"),
    path("exam/<uuid:session_public_id>/check-in/", CheckInView.as_view(), name="exam-check-in"),
    path(
        "exam/<uuid:session_public_id>/status/",
        CandidateStatusView.as_view(),
        name="exam-session-status",
    ),
    path(
        "exam/<uuid:session_public_id>/responses/",
        CandidateResponsesView.as_view(),
        name="exam-session-responses",
    ),
    path(
        "exam/<uuid:session_public_id>/hand-in/",
        CandidateHandInView.as_view(),
        name="exam-session-hand-in",
    ),
    path(
        "exam/<uuid:session_public_id>/signals/",
        CandidateSignalsView.as_view(),
        name="exam-session-signals",
    ),
    path(
        "exam/<uuid:session_public_id>/device-check/",
        CandidateDeviceCheckView.as_view(),
        name="exam-session-device-check",
    ),
    path(
        "exam/<uuid:session_public_id>/device-trial/",
        CandidateDeviceTrialView.as_view(),
        name="exam-session-device-trial",
    ),
    path(
        "exam/<uuid:session_public_id>/help/",
        CandidateHelpView.as_view(),
        name="exam-session-help",
    ),
    path("exam/<uuid:session_public_id>/staff/", StaffSignInView.as_view(), name="exam-staff-sign-in"),
    path(
        "exam/<uuid:session_public_id>/staff/sign-out/",
        StaffSignOutView.as_view(),
        name="exam-staff-sign-out",
    ),
    path(
        "exam/<uuid:session_public_id>/workstation/",
        WorkstationRegisterView.as_view(),
        name="exam-workstation",
    ),
    path(
        "exam/<uuid:session_public_id>/invigilate/",
        InvigilatorScreenView.as_view(),
        name="exam-invigilate",
    ),
    path(
        "exam/<uuid:session_public_id>/invigilate/board/",
        InvigilatorBoardView.as_view(),
        name="exam-invigilate-board",
    ),
    path(
        "exam/<uuid:session_public_id>/invigilate/command/",
        InvigilatorCommandView.as_view(),
        name="exam-invigilate-command",
    ),
    path(
        "exam/<uuid:session_public_id>/invigilate/candidates/<uuid:candidate_public_id>/",
        CandidateHistoryView.as_view(),
        name="exam-invigilate-history",
    ),
    path("exam/<uuid:session_public_id>/", CandidateSessionView.as_view(), name="exam-session"),
]

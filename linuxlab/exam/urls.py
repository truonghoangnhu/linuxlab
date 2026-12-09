from django.urls import path

from linuxlab.exam.views import (
    CandidateResponsesView,
    CandidateSessionView,
    CandidateStatusView,
    CheckInView,
)

urlpatterns = [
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
    path("exam/<uuid:session_public_id>/", CandidateSessionView.as_view(), name="exam-session"),
]

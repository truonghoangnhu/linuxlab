from django.urls import path

from linuxlab.exam.views import CandidateSessionView, CheckInView

urlpatterns = [
    path("exam/<uuid:session_public_id>/check-in/", CheckInView.as_view(), name="exam-check-in"),
    path("exam/<uuid:session_public_id>/", CandidateSessionView.as_view(), name="exam-session"),
]

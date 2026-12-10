"""Shared by the exam tests: workstations (Phase 2 backlog E10; ADR-020
point 3). A candidate signs in only on a registered machine, so the
`client` of these tests is one -- labelled M01 -- and a test that needs
another machine registers it with `register_machine`.
"""

import secrets

import pytest
from django.utils import timezone

from linuxlab.exam.models import ExamWorkstation
from linuxlab.exam.workstations import WORKSTATION_COOKIE, token_hash


@pytest.fixture
def register_machine(db):
    def register(client, label):
        token = secrets.token_urlsafe(32)
        ExamWorkstation.objects.create(
            label=label, token_hash=token_hash(token), registered_at=timezone.now()
        )
        client.cookies[WORKSTATION_COOKIE] = token
        return client

    return register


@pytest.fixture
def client(client, register_machine):
    return register_machine(client, "M01")

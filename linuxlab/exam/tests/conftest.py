"""Shared by the exam tests.

Workstations (Phase 2 backlog E10; ADR-020 point 3): a candidate signs in
only on a registered machine, so the `client` of these tests is one --
labelled M01 -- and a test that needs another machine registers it with
`register_machine`.

Transport (Phase 2 backlog E11; ADR-019 point 6): exam routes answer only
over TLS, so every test client of these tests speaks HTTPS. A test about
plain HTTP sets `plain_http = True` on its client.
"""

import secrets

import pytest
from django.test.client import RequestFactory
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


@pytest.fixture(autouse=True)
def over_tls(monkeypatch):
    original = RequestFactory.generic

    def generic(self, method, path, *args, **kwargs):
        kwargs["secure"] = not getattr(self, "plain_http", False)
        return original(self, method, path, *args[:2], **kwargs)

    monkeypatch.setattr(RequestFactory, "generic", generic)

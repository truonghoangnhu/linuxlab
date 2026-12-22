"""Phase 2 backlog E13: the operator surface of the session dossier. On
the Node: show the signing key, export a dossier to a file. Anywhere:
verify a dossier file and show one candidate from it.
"""

import hashlib
import io
import stat

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from linuxlab.exam.dossier_reader import read_dossier, verify_dossier
from linuxlab.exam.models import ExamEvent
from linuxlab.exam.tests._dossier_world import (
    NODE_ID,
    World,
    as_json,
    members,
    new_signing_key,
    origin_says,
    pack,
    played_session,
    private_pem,
    public_pem,
    raw_public,
    with_log,
)
from linuxlab.sync.dossier_keys import signing_key_fingerprint

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def node(settings):
    settings.LINUXLAB_PROFILE = "node"
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = True
    settings.LINUXLAB_SYNC_ENABLED = False
    settings.LINUXLAB_NODE_ID = str(NODE_ID)
    settings.LINUXLAB_SYNC_SECRET = None
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def node_key(tmp_path, monkeypatch):
    key = new_signing_key()
    path = tmp_path / "dossier-signing.key"
    path.write_bytes(private_pem(key))
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", path)
    return key


@pytest.fixture
def world(node_key):
    return played_session()


@pytest.fixture
def out_dir(tmp_path):
    path = tmp_path / "out"
    path.mkdir()
    return path


def _run(*args):
    out = io.StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


def _export(world, out_dir, actor=None):
    return _run(
        "manage_node_exam_dossier",
        "export",
        "--session",
        str(world.session.public_id),
        "--actor",
        str((actor or world.invigilator).public_id),
        "--output-dir",
        str(out_dir),
    )


@pytest.fixture
def dossier_file(world, out_dir):
    _export(world, out_dir)
    (path,) = out_dir.iterdir()
    return path


@pytest.fixture
def public_key_file(tmp_path, node_key):
    path = tmp_path / "node-dossier-public.pem"
    path.write_bytes(public_pem(node_key))
    return path


# --- the Node: key ---------------------------------------------------------------------------


def test_the_node_shows_its_dossier_key_for_central(node_key):
    out = _run("manage_node_exam_dossier", "key")

    assert f"fingerprint: {signing_key_fingerprint(raw_public(node_key))}" in out
    assert public_pem(node_key).decode("ascii") in out
    assert "PRIVATE" not in out


def test_a_node_without_its_key_is_told_so(tmp_path, monkeypatch):
    monkeypatch.setattr("linuxlab.sync.dossier_keys._PRIVATE_KEY_PATH", tmp_path / "none.key")

    with pytest.raises(CommandError, match="dossier signing key"):
        _run("manage_node_exam_dossier", "key")


def test_the_node_commands_run_only_where_exams_are_conducted(node_key, settings):
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    with pytest.raises(CommandError, match="LINUXLAB_CAN_CONDUCT_EXAMS"):
        _run("manage_node_exam_dossier", "key")


# --- the Node: export ------------------------------------------------------------------------


def test_the_export_writes_one_private_file_and_says_what_it_is(world, out_dir, node_key):
    out = _export(world, out_dir)

    (path,) = out_dir.iterdir()
    content = path.read_bytes()
    assert path.name.startswith(f"dossier-{world.session.public_id}-")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert f"dossier: {path}" in out
    assert f"sha256: {hashlib.sha256(content).hexdigest()}" in out
    assert f"signed by: {signing_key_fingerprint(raw_public(node_key))}" in out
    assert "submissions: 2" in out
    assert verify_dossier(read_dossier(content), trusted_public_key=raw_public(node_key)).intact
    assert as_json(members(content)["manifest.json"])["node_id"] == str(NODE_ID)
    # It tells the operator what the file holds.
    assert "answer keys" in out


def test_the_export_refuses_whoever_may_not_export(world, out_dir):
    with pytest.raises(CommandError, match="not allowed"):
        _export(world, out_dir, actor=world.teacher)
    with pytest.raises(CommandError, match="no account"):
        _run(
            "manage_node_exam_dossier",
            "export",
            "--session",
            str(world.session.public_id),
            "--actor",
            "giam-thi",
            "--output-dir",
            str(out_dir),
        )

    assert list(out_dir.iterdir()) == []
    assert not ExamEvent.objects.filter(action="dossier.exported").exists()


def test_the_export_refuses_an_unknown_or_an_open_session(node_key, out_dir):
    world = World().start()

    with pytest.raises(CommandError, match="not closed"):
        _export(world, out_dir)
    with pytest.raises(CommandError, match="no exam session"):
        _run(
            "manage_node_exam_dossier",
            "export",
            "--session",
            "99999999-2222-4333-8444-555555555555",
            "--actor",
            str(world.invigilator.public_id),
            "--output-dir",
            str(out_dir),
        )
    assert list(out_dir.iterdir()) == []


def test_the_export_needs_a_directory_that_exists(world, tmp_path):
    with pytest.raises(CommandError, match="not a directory"):
        _export(world, tmp_path / "missing")

    assert not ExamEvent.objects.filter(action="dossier.exported").exists()


def test_the_export_needs_the_identity_of_the_node(world, out_dir, settings):
    settings.LINUXLAB_NODE_ID = None

    with pytest.raises(CommandError, match="LINUXLAB_NODE_ID"):
        _export(world, out_dir)


# --- anywhere: verify ------------------------------------------------------------------------


def test_verifying_against_the_nodes_key_says_the_dossier_is_intact(
    world, dossier_file, public_key_file, node_key, django_db_blocker
):
    with django_db_blocker.block():
        out = _run(
            "manage_exam_dossier",
            "verify",
            str(dossier_file),
            "--public-key-file",
            str(public_key_file),
        )

    assert f"session: {world.session.public_id} (Ca sáng 10A1)" in out
    assert f"node: {NODE_ID}" in out
    assert f"signed by: {signing_key_fingerprint(raw_public(node_key))}" in out
    assert "signature: valid, by the key given" in out
    assert "candidates: 3, submissions: 2, gradings: 2" in out
    # ADR-020 point 4: whoever reads a result reads its conditions.
    assert "conditions: purpose mock, protection level supervised" in out
    assert "OK: nothing wrong was found" in out


def test_verifying_without_a_key_says_the_fingerprint_must_be_compared(dossier_file):
    out = _run("manage_exam_dossier", "verify", str(dossier_file))

    assert "signature: valid, by a key NOT checked" in out
    assert "compare the fingerprint" in out
    assert "OK: nothing wrong was found" in out


def test_verifying_works_where_no_exam_is_conducted(dossier_file, settings):
    settings.LINUXLAB_PROFILE = "central"
    settings.LINUXLAB_CAN_CONDUCT_EXAMS = False

    assert "OK: nothing wrong was found" in _run("manage_exam_dossier", "verify", str(dossier_file))


def test_a_changed_dossier_fails_verification_and_says_why(dossier_file, public_key_file):
    files = members(dossier_file.read_bytes())
    files["results.csv"] = files["results.csv"].replace(b"6.25", b"9.75")
    dossier_file.write_bytes(pack(files))
    out = io.StringIO()

    with pytest.raises(CommandError, match="2 problems"):
        call_command(
            "manage_exam_dossier",
            "verify",
            str(dossier_file),
            "--public-key-file",
            str(public_key_file),
            stdout=out,
        )

    assert "PROBLEM: results.csv: does not match the hash in the manifest" in out.getvalue()
    assert "PROBLEM: results.csv: does not match the records" in out.getvalue()
    assert "OK" not in out.getvalue()


def test_conditions_the_log_contradicts_fail_verification_under_a_valid_signature(
    dossier_file, public_key_file, node_key
):
    dossier_file.write_bytes(
        with_log(
            dossier_file.read_bytes(),
            origin_says(purpose="graded", protection_level="kiosk"),
            node_key,
        )
    )
    out = io.StringIO()

    with pytest.raises(CommandError, match="1 problem"):
        call_command(
            "manage_exam_dossier",
            "verify",
            str(dossier_file),
            "--public-key-file",
            str(public_key_file),
            stdout=out,
        )

    assert "signature: valid, by the key given" in out.getvalue()
    assert "PROBLEM: events.json: event 1 (session.created)" in out.getvalue()
    assert "OK" not in out.getvalue()


def test_conditions_the_log_never_recorded_are_noted_beside_the_result(
    dossier_file, public_key_file, node_key
):
    assert "NOTE:" not in _run("manage_exam_dossier", "verify", str(dossier_file))
    dossier_file.write_bytes(with_log(dossier_file.read_bytes(), origin_says(), node_key))

    out = _run(
        "manage_exam_dossier", "verify", str(dossier_file), "--public-key-file", str(public_key_file)
    )

    assert "NOTE: events.json: event 1 (session.created) records neither" in out
    assert "OK: nothing wrong was found" in out


def test_a_dossier_of_another_key_fails_verification(dossier_file, tmp_path):
    other = tmp_path / "other.pem"
    other.write_bytes(public_pem(new_signing_key()))

    with pytest.raises(CommandError, match="1 problem"):
        _run("manage_exam_dossier", "verify", str(dossier_file), "--public-key-file", str(other))


def test_what_is_not_a_dossier_or_not_a_key_is_refused(dossier_file, tmp_path):
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")

    with pytest.raises(CommandError, match="not a readable ZIP"):
        _run("manage_exam_dossier", "verify", str(junk))
    with pytest.raises(CommandError, match="cannot read"):
        _run("manage_exam_dossier", "verify", str(tmp_path / "missing.zip"))
    with pytest.raises(CommandError, match="Ed25519 public key"):
        _run("manage_exam_dossier", "verify", str(dossier_file), "--public-key-file", str(junk))


# --- anywhere: show --------------------------------------------------------------------------


def test_showing_a_candidate_rebuilds_paper_answers_and_score(
    world, dossier_file, django_db_blocker
):
    with django_db_blocker.block():
        out = _run("manage_exam_dossier", "show", str(dossier_file), "--candidate", "002")

    assert "candidate: 002 Trần Thị Nghiệm (10A1)" in out
    assert "score: 6.25 / 10 (grading 1, initial)" in out
    assert "sealed: submitted" in out
    assert out.count("Câu hỏi số") == 8
    assert out.count("[x]") == 8
    assert "right" in out
    assert "wrong" in out
    assert "submission.sealed" in out


def test_showing_a_candidate_who_never_came(dossier_file):
    out = _run("manage_exam_dossier", "show", str(dossier_file), "--candidate", "003")

    assert "candidate: 003 Lê Văn Vắng (10A2)" in out
    assert "no attempt and no submission" in out


def test_showing_refuses_an_unknown_candidate_and_a_dossier_that_does_not_verify(dossier_file):
    with pytest.raises(CommandError, match="no candidate"):
        _run("manage_exam_dossier", "show", str(dossier_file), "--candidate", "999")

    files = members(dossier_file.read_bytes())
    files["results.csv"] = files["results.csv"] + b"x"
    dossier_file.write_bytes(pack(files))
    with pytest.raises(CommandError, match="does not verify"):
        _run("manage_exam_dossier", "show", str(dossier_file), "--candidate", "001")

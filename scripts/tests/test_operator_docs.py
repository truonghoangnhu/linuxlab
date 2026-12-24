"""Task 15 Task 13: modular operator runbooks (spec section 21,
"Operator Documentation").

Pure-Python, filesystem-only, database-free: these check structural/
contractual properties of the operator documentation under
`docs/operator/` -- never exact prose wording, paragraph order, or
formatting.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OPERATOR_ROOT = REPO_ROOT / "docs" / "operator"

REQUIRED_FILES = [
    "README.md",
    "installation.md",
    "central.md",
    "node.md",
    "configuration.md",
    "deployment-systemd-caddy.md",
    "backup-restore.md",
    "sync-operations.md",
    "troubleshooting.md",
    "phase1-release-checklist.md",
    "exam-packages.md",
    "exam-results.md",
    "exam-dossier.md",
]

# The only release-gate CLI flag that actually exists
# (`scripts/phase1_release_gate.py --help`).
REAL_RELEASE_GATE_FLAGS = {"--keep-on-failure", "-h", "--help"}

# Real deployment template filenames (Task 12, spec section 20) that
# operator docs must reference rather than a parallel/invented path.
REAL_TEMPLATE_PATHS = [
    "deploy/systemd/linuxlab-central.service",
    "deploy/systemd/linuxlab-node.service",
    "deploy/caddy/Caddyfile.central.example",
    "deploy/caddy/Caddyfile.node.example",
    "deploy/env/central.env.example",
    "deploy/env/node.env.example",
]

# Real release-gate exit codes (spec section 18, "Failure Model").
EXIT_CODE_NAMES = [
    "PRECHECK_FAILURE",
    "STARTUP_FAILURE",
    "SCENARIO_FAILURE",
    "CLEANUP_FAILURE",
]


def _read(name: str) -> str:
    return (OPERATOR_ROOT / name).read_text()


def _all_docs_text() -> str:
    return "\n".join(_read(name) for name in REQUIRED_FILES)


# --- existence -----------------------------------------------------------


def test_required_operator_files_exist():
    for name in REQUIRED_FILES:
        path = OPERATOR_ROOT / name
        assert path.is_file(), f"missing required operator doc: {path}"


def test_no_unresolved_placeholder_markers():
    for name in REQUIRED_FILES:
        text = _read(name)
        for marker in ("TODO", "TBD", "FIXME"):
            assert marker not in text, f"{name} contains unresolved {marker!r} marker"


# --- deployment template cross-check --------------------------------------


def test_deployment_doc_references_real_template_paths():
    text = _read("deployment-systemd-caddy.md")
    for template_path in REAL_TEMPLATE_PATHS:
        assert template_path in text, (
            f"deployment-systemd-caddy.md must reference real template {template_path}"
        )


def test_operator_docs_do_not_invent_parallel_deployment_paths():
    text = _all_docs_text()
    # No operator doc may instruct adding an actual ExecStartPre=...migrate
    # systemd directive -- Task 12 deliberately keeps migration an
    # explicit, separate operator step. (Prose *describing* the templates'
    # lack of one, e.g. "no ExecStartPre= directive", is fine -- only a
    # line that pairs the directive with a migrate invocation would be a
    # real instruction to add automatic migration.)
    for line in text.splitlines():
        if line.strip().startswith("ExecStartPre="):
            assert "migrate" not in line.lower()


# --- migrations ------------------------------------------------------------


def test_migration_procedure_is_explicit_not_automatic():
    text = _read("central.md") + _read("node.md")
    assert "manage.py migrate" in text
    lowered = text.lower()
    assert "explicit" in lowered


# --- release gate CLI --------------------------------------------------


def test_release_checklist_only_references_real_release_gate_flags():
    text = _read("phase1-release-checklist.md") + _read("troubleshooting.md")
    # Scope to lines that actually reference the release-gate script --
    # other tools documented elsewhere (journalctl, manage.py, ...) have
    # their own real flags that are out of scope for this check.
    for line in text.splitlines():
        if "phase1_release_gate.py" not in line and "release-gate" not in line:
            continue
        for flag in re.findall(r"--[a-z][a-z-]*", line):
            assert flag in REAL_RELEASE_GATE_FLAGS, (
                f"operator docs reference a release-gate flag {flag!r} that does not exist"
            )


def test_release_checklist_references_real_exit_codes():
    text = _read("phase1-release-checklist.md") + _read("troubleshooting.md")
    combined_exit_code_text = text
    assert any(name in combined_exit_code_text for name in EXIT_CODE_NAMES)


# --- platform policy -----------------------------------------------------


def test_installation_states_linux_is_production_macos_is_dev_only():
    text = _read("installation.md")
    assert "Linux" in text
    lowered = text.lower()
    assert "macos" in lowered
    assert "development-only" in lowered or "development only" in lowered


def test_no_nonexistent_macos_bypass_flag_documented():
    text = _all_docs_text()
    assert "macos-bypass" not in text.lower()
    assert "--skip-platform-check" not in text
    assert "check_platform=False" not in text


# --- node placeholder hostname -------------------------------------------


def test_node_docs_mention_replacing_example_invalid_placeholder():
    text = _read("node.md") + _read("configuration.md")
    assert "node.example.invalid" in text
    lowered = text.lower()
    assert "replace" in lowered


def test_node_docs_explain_allowed_hosts_and_public_url_consistency():
    text = _read("node.md") + _read("configuration.md")
    assert "DJANGO_ALLOWED_HOSTS" in text
    assert "WAGTAILADMIN_BASE_URL" in text


# --- exam sessions over HTTPS (ADR-019 point 6) ----------------------------


def test_node_docs_explain_https_for_exam_sessions():
    text = _read("node.md")
    assert "tls internal" in text
    assert "root.crt" in text, "node.md must say which certificate workstations install"
    assert "https://" in text
    assert "exam-packages.md" in text


def test_exam_docs_send_the_invigilator_to_the_https_address():
    text = _read("exam-packages.md")
    assert "https://<node-name>/exam/unlock/" in text
    assert "node.md" in text


def test_exam_results_doc_covers_the_way_to_central_and_a_long_outage():
    text = _read("exam-results.md")
    assert "exam.submission.sealed" in text
    assert "manage_node_exam_results queue --session" in text
    assert "manage_central_exam_results receive" in text
    assert "sync_events requeue --all --event-type-prefix exam." in text
    assert "tried 12 received exam results: 10 stored, 1 already held, 1 not stored" in text
    assert "at most 500 per run" in text
    assert "SYNC_DEAD_LETTER_TRANSIENT" in text
    assert "sync-operations.md" in text


def test_exam_dossier_doc_covers_key_export_verification_and_reconciliation():
    """Phase 2 backlog E13 (ADR-017 point 9; ADR-019 point 3; R43)."""
    text = _read("exam-dossier.md")
    # The Node's signing key: where it lives, how Central learns it.
    assert "/etc/linuxlab/keys/dossier-signing.key" in text
    assert "openssl genpkey -algorithm ed25519" in text
    assert "manage_node_exam_dossier key" in text
    assert "manage_sync_node set-dossier-key" in text
    # Export, verification with no database, one candidate.
    assert "manage_node_exam_dossier export --session" in text
    assert "manage_exam_dossier verify" in text
    assert "--public-key-file" in text
    assert "manage_exam_dossier show" in text
    # Every member of the archive is named.
    for member in (
        "manifest.json",
        "signature.json",
        "exam-version.json",
        "questions.json",
        "roster.json",
        "staff.json",
        "attempts.json",
        "submissions.json",
        "gradings.json",
        "events.json",
        "results.csv",
        "README.txt",
    ):
        assert f"`{member}`" in text, f"exam-dossier.md must describe {member}"
    # What it holds and what the signature does not prove.
    assert "answer keys" in text
    assert "root" in text
    # ADR-020 points 4 and 5: the dossier states the conditions.
    assert "not recorded" not in text
    for word in ("`mock`", "`supervised`", "`graded`", "`kiosk`", '`"conditions"`'):
        assert word in text, f"exam-dossier.md must explain {word}"
    # E13 F01, F02: conditions the log does not support, earlier dossiers.
    prose = " ".join(text.split())
    assert "`NOTE:`" in prose
    # Shown by both commands, and in the archive's own README.
    assert "`manage_central_exam_results reconcile` prints the same `NOTE:`" in prose
    assert "“Lưu ý: Nhật ký gốc không ghi nhận mục đích và mức bảo vệ của ca thi." in prose
    assert "`package.unlocked`" in prose
    assert "`session.created`" in prose
    assert "The dossier format is still version 1" in prose
    assert "`null`" in prose
    assert "does not by itself mean that the archive was tampered with" in prose
    assert "Keep the original signed archive unchanged" in prose
    assert "not proof" in prose
    # Central: listing, failures, reconciliation, regrade.
    assert "manage_central_exam_results list --session" in text
    assert "manage_central_exam_results failed" in text
    assert "manage_central_exam_results reconcile --dossier" in text
    for word in ("MISSING", "CONFLICT", "ONLY ON CENTRAL", "REGRADED"):
        assert word in text
    assert "exam-results.md" in text


def test_exam_packages_doc_states_the_conditions_a_session_is_planned_under():
    """ADR-020 points 4 and 5: purpose and protection level."""
    text = _read("exam-packages.md")
    for word in ("`mock`", "`supervised`", "`graded`", "`kiosk`"):
        assert word in text, f"exam-packages.md must explain {word}"
    assert "ADR-020" in text
    # A package of the earlier payload format is refused: build it again.
    assert "format 2" in text
    assert "build it again" in text


def test_other_docs_point_at_the_dossier_and_its_key():
    assert "exam-dossier.md" in _read("exam-results.md")
    assert "dossier-signing.key" in _read("configuration.md")
    assert "dossier-signing.key" in _read("backup-restore.md")
    assert "exam-dossier.md" in _read("node.md")


def test_sync_doc_shows_how_to_requeue_all_dead_letters():
    text = _read("sync-operations.md")
    assert "sync_events requeue --all" in text
    assert "--event-type-prefix" in text
    assert "exam-results.md" in text


def test_sync_doc_tells_causes_of_dead_letters_apart():
    """Review finding F06: a requeue is the answer to an outage only."""
    text = _read("sync-operations.md")
    for cause in ("outage", "authentication", "protocol", "invalid_payload", "rejected"):
        assert f"| `{cause}` |" in text
    assert "sync_events requeue --all --cause authentication" in text
    assert "Do not requeue" in text
    assert "INVALID_PAYLOAD" in text
    assert "INVALID_PAYLOAD" in _read("exam-results.md")


def test_deployment_doc_shows_both_node_listeners():
    text = _read("deployment-systemd-caddy.md")
    assert ":8080 {" in text
    assert "tls internal" in text


# --- central HTTPS ---------------------------------------------------------


def test_central_https_requirement_is_represented():
    text = _read("central.md") + _read("deployment-systemd-caddy.md")
    assert "HTTPS" in text


# --- secrets ---------------------------------------------------------------


FORBIDDEN_SECRET_TOKENS = ("BEGIN RSA", "BEGIN OPENSSH", "BEGIN PRIVATE KEY")


def test_no_embedded_real_looking_secrets():
    text = _all_docs_text()
    for token in FORBIDDEN_SECRET_TOKENS:
        assert token not in text
    # Every POSTGRES_PASSWORD/DJANGO_SECRET_KEY/SYNC_SECRET example must be
    # an obvious placeholder, never a real-looking configured value.
    for match in re.finditer(r"^(POSTGRES_PASSWORD|DJANGO_SECRET_KEY|LINUXLAB_SYNC_SECRET)=(\S+)", text, re.MULTILINE):
        value = match.group(2).strip("`\"'")
        assert "changeme" in value.lower() or "<" in value, (
            f"{match.group(1)} example value {value!r} does not look like a placeholder"
        )


def test_sync_operations_does_not_instruct_direct_sql_mutation():
    text = _read("sync-operations.md")
    lowered = text.lower()
    assert "update outboxmessage" not in lowered
    assert "update inboxmessage" not in lowered
    assert "raw sql" not in lowered or "must not" in lowered


# --- README routes operators -------------------------------------------


def test_readme_links_every_other_operator_doc():
    text = _read("README.md")
    for name in REQUIRED_FILES:
        if name == "README.md":
            continue
        assert name in text, f"README.md must route operators to {name}"


def test_the_exam_room_doc_covers_the_check_the_trial_and_help():
    """Phase 2 backlog E17: an invigilator learns from one page what a
    machine is checked for, with the limits in force, and what each
    column of the screen means."""
    settings = (REPO_ROOT / "linuxlab" / "settings" / "base.py").read_text()
    text = _read("exam-room-readiness.md")
    assert "exam-room-readiness.md" in _read("README.md")
    limits = {
        "LINUXLAB_EXAM_DEVICE_MIN_SCREEN_WIDTH": "1024×720",
        "LINUXLAB_EXAM_DEVICE_MIN_SCREEN_HEIGHT": "1024×720",
        "LINUXLAB_EXAM_DEVICE_MAX_ROUND_TRIP_MS": "1000 ms",
        "LINUXLAB_EXAM_DEVICE_MAX_CLOCK_SKEW_SECONDS": "300 seconds",
    }
    for setting, words in limits.items():
        assert setting in text
        value = re.search(rf"^{setting} = (\d+)$", settings, re.MULTILINE).group(1)
        assert value in words
        assert words in text
    for action in (
        "client.device_checked",
        "client.device_trial_completed",
        "candidate.help_requested",
        "candidate.help_resolved",
    ):
        assert f"`{action}`" in text
    for words in ("Kiểm tra máy", "Bài thử thiết bị", "Cần trợ giúp", "Đã trợ giúp xong"):
        assert words in text
    assert "not a protection" in text

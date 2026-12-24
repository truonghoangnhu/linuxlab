# LinuxLab operator documentation

LinuxLab is one Django/Wagtail codebase deployed as two profiles, Central
and Node — never separate forks, never a shared or replicated database.
This directory is the operator-facing counterpart to the architecture and
implementation docs: it documents what is actually shipped and runnable
today, not aspirational future features.

Start here based on what you're trying to do:

## LinuxLab reported an error — where do I look?

[Khi LinuxLab báo lỗi, tra ở đâu?](khi-linuxlab-bao-loi-tra-o-dau.md) —
start at Central with the code from the screen (`OP-…` or `INC-…`):
`manage.py ops_lookup <code>` names the Node it came from and where the
result stands. Also covers the incident intake contact and bug records
(`BUG-…`), with a complete worked example (in Vietnamese).

## I'm setting up a new host

1. [installation.md](installation.md) — production prerequisites (Linux,
   Python 3.12, PostgreSQL 18, Gunicorn, Caddy, systemd) and the initial
   application install.
2. [configuration.md](configuration.md) — every environment
   variable/setting, classified COMMON / CENTRAL-ONLY / NODE-ONLY /
   SECRET / OPTIONAL.
3. [deployment-systemd-caddy.md](deployment-systemd-caddy.md) — the
   versioned systemd/Caddy/env reference templates and how to install
   them.

## I run a Central deployment

[central.md](central.md) — content publication, Node registration
lifecycle, readiness, safe restart/recovery, HTTPS.

## I run a Node classroom deployment

[node.md](node.md) — package activation/runtime, local offline operation,
the sync worker, safe restart, classroom LAN hostname setup, HTTPS for
exam sessions.

## I'm preparing an exam session

[exam-packages.md](exam-packages.md) — the Node's exam encryption key,
building the encrypted exam package on Central, importing it on the Node,
and unlocking it in the exam room with the unlock code.

[exam-results.md](exam-results.md) — how sealed submissions reach Central,
what Central keeps, and requeueing results after a long outage.

[exam-dossier.md](exam-dossier.md) — the Node's dossier signing key,
exporting the signed record of a closed session, verifying it and reading
one candidate from it with no database, and comparing it with what
Central received.

## I'm invigilating an exam session

[exam-room-readiness.md](exam-room-readiness.md) — the check of each
candidate's machine before the paper and what to do with a machine that
fails it, the device trial, and a candidate's request for help on the
invigilator's screen.

## I need to back up or recover a deployment

[backup-restore.md](backup-restore.md) — database dump/restore procedure,
secrets/key backup, and the application-level checks required after a
restore (a successful `pg_restore` alone is not proof of a good restore).

## Sync between Node and Central isn't working

[sync-operations.md](sync-operations.md) — Node provisioning, credential
issue/rotate/revoke, running the sync worker, and how to read
pending/dead-letter state, 400 vs 413 responses, and retry/backoff
behavior.

## Something is broken and I don't know where to start

[troubleshooting.md](troubleshooting.md) — the reference diagnosis order
(`/healthz` → `/readyz` → service status → logs → database → migrations →
profile → package lifecycle → sync credential → Outbox/Inbox state), with
the exact symptoms this repository has actually been built to explain.

## I'm signing off on the Phase 1 release

[phase1-release-checklist.md](phase1-release-checklist.md) — the human
approval checklist. It does not create a git tag; a release/tag remains a
separate, explicit human action.

## Platform policy

Linux is the Phase 1 production/reference release environment. macOS is
supported for local development only — a shipped release-gate run on
macOS fails at the precheck stage by design, and there is no bypass flag
for it.

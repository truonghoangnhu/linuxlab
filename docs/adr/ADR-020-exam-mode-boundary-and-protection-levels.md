# ADR-020 — Exam-Mode Boundary and Protection Levels

**Status:** Accepted (2026-12-09), effective on merge of PR #8 under ADR-015 section 1.

## Context

Official Letter 8709/BGDĐT-QLCL, Appendix IV, asks that during a test a pupil cannot open other applications, use unauthorized peripherals, remote-access software or a second screen (requirement R31), and that the system warns when a pupil opens something not allowed (R32).

The Architecture Spec is explicit about what web software can and cannot do: "LinuxLab web software alone does not guarantee kiosk-level exam security." Restricting Alt+Tab, USB, external applications, network destinations and the desktop belongs to the Open Lab deployment/exam-mode profile; classroom tools such as Veyon stay external (section 14.4).

The first mock exam session will run without a kiosk profile (roadmap, backlog E19 comes later). This ADR fixes who is responsible for what, what the software records, and what it is allowed to claim.

## Decision

### 1. Three layers, three owners

| Layer | Owner | Does |
| --- | --- | --- |
| Exam engine | This repository (`linuxlab.exam`) | Identity, one active client per candidate, timing, autosave, sealing, audit, and the signals of point 2 |
| Workstation exam-mode profile | A deployment artifact outside the Django application (Open Lab profile, backlog E19) | Kiosk browser; no switching to other applications; no USB storage; no second screen; no remote access; network limited to the Node |
| People and external tools | The school | Invigilators in the room; classroom tools such as Veyon, which are never a dependency of LinuxLab |

The Django application never runs a command on a workstation and ships no agent in the first scope. Exam content never contains operating-system lockdown instructions, for the same reason lessons never contain container runtime details (invariant 13).

### 2. Signals, not verdicts

The exam page reports to the Node when it loses focus or visibility, when it leaves full screen, and when it reconnects; the Node itself notes a refused second sign-in and a refused request from a revoked client. Each signal:

- appears on the invigilator screen within a few seconds;
- is written as an `ExamEvent` with its time and workstation;
- is labelled, on screen and in every export, as a signal and not as evidence of cheating.

The software applies no penalty by itself. A warning, a pause or a suspension is a person's decision, recorded with that person and the reason.

### 3. Workstation registration

Every workstation used in a session is registered on the Node beforehand and given a label (for example `M12`). Registration stores an opaque token in a long-lived secure cookie on the workstation and its hash on the Node. The label is what `ExamEvent` records, what "move to another workstation" refers to, and what lets the Node refuse a machine that was not prepared.

Registration identifies a machine. It does not prove anything about the state of that machine.

### 4. A protection level on every session

| Level | Means |
| --- | --- |
| `supervised` | Registered workstations, invigilators in the room, signals of point 2 |
| `kiosk` | As above, and every workstation presents the credential that the exam-mode profile installs |

The level is set when the session is planned, stored with the session, and printed in the session record and the dossier, so that anyone reading a result knows under which conditions the test ran.

### 5. Graded tests wait for the kiosk level

A session has a purpose: `mock` or `graded`. The software refuses to open a `graded` session at the `supervised` level. The mock exam session is `mock` at `supervised`, and its record says so. This guard is lifted only by a later ADR, once the exam-mode profile exists and has been tried.

### 6. The kiosk credential (later)

The exam-mode profile installs a secret on each workstation, which the kiosk browser presents to the Node — a client certificate issued by the Node's certificate authority (ADR-019) or an equivalent. Possession shows that the profile was installed on that machine. It is not remote attestation and is never described as such. The design of the profile is its own task (E19); this ADR fixes only the boundary.

### 7. Pausing

An invigilator can pause one candidate or the whole session; paused time does not count against the deadline; the reason is recorded. Stopping a session for force majeure and falling back to paper is the school's procedure (Appendix I point 6); recording it in the software is backlog E21.

## Alternatives considered

- **Make a lockdown browser a requirement of LinuxLab.** Rejected: it would tie the engine to one external product and to one operating system; it can still be the browser inside the exam-mode profile.
- **A LinuxLab agent on each workstation.** Rejected for now: a second program to install, update and trust, in a single-owner project; reconsidered with E19.
- **Camera or screen recording.** Rejected: disproportionate for periodic school tests and a personal-data burden the project should not take on.
- **Automatic penalties on signals.** Rejected: a lost focus has innocent causes; only a person can judge.

## Consequences

- The mock session depends on invigilators, as a paper test does. The software adds signals and a complete record.
- A reader of any result can see its protection level; LinuxLab never claims more than the layer that was actually present.
- R31 stays open until E19. R32 is met by point 2.
- Workstation registration is a small step before the first session in a lab and is reused afterwards.

## Owner decisions

Decided by the Owner on 2026-12-09:

1. The software refuses `graded` sessions until the kiosk level exists (point 5).

Defaults that stand as written unless the Owner changes them:

- A workstation may be registered by the Node administrator or by an invigilator of the session.

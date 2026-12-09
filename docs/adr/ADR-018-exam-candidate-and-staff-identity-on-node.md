# ADR-018 — Exam Candidate and Staff Identity on a Node

**Status:** Accepted (2026-12-09), effective on merge of PR #8 under ADR-015 section 1.

## Context

Learning needs no account (ADR-006, ADR-012). A test needs to know who sat it, who supervised it, and who did what. The Architecture Spec says how: formal exam identity is modelled through `ExamCandidate`, not by widening every learner profile (section 20); roles are assignments scoped to a context (section 11.3); Central passwords are never copied to a Node, and offline credentials are limited by Node, context and time (section 11.4, invariant 14).

Today a learner on a Node is an anonymous browser cookie (`linuxlab/sync/views.py`, `_resolve_node_learner`). `Account` is the plain Django account. `RoleAssignment` already lists `ExamInvigilator`, and `linuxlab/identity/policies.py` implements `can(actor, action, resource, context)` with one action so far.

Requirements covered: R08 (roles per test), R09, R10, R11 (candidate identity on the Node), R23 (one active client), R42 (personal data).

## Decision

### 1. `ExamCandidate`: a roster entry, not an account

`ExamCandidate` is owned by `linuxlab.exam` and belongs to exactly one `ExamSession`. It is neither an `Account` nor a `Learner`, and sitting a test creates neither.

Its personal fields are a fixed allow-list:

| Field | Meaning |
| --- | --- |
| `public_id` | UUID; the only candidate identifier in events sent to Central |
| `candidate_number` | The exam number for this session (số báo danh); unique within the session |
| `display_name` | Name as printed on the session list |
| `group_label` | Class or group, free text |
| `external_ref` | Optional: the school's own student code, only when the school supplies it, to join results back to its records |

No date of birth, national identifier, photograph or contact detail. A new field needs a change to this ADR.

### 2. Candidate credential: one access code per candidate per session

- The roster is frozen on Central. For each candidate Central generates an access code, shows it once for printing the candidate slips, and stores only its hash (Django's password hasher).
- The hash travels to the Node inside the encrypted exam package (ADR-019). The plain code never does.
- A code is valid only for its session, on the Node the package was built for, from check-in opening until the session is closed. After that it is refused.
- Sign-in on the session's check-in page takes the candidate number and the access code.
- Format: 8 characters from an alphabet without look-alike characters. Guessing through the page is throttled: after a configured number of failures the candidate is locked for a short time and an `ExamEvent` is written. Guessing against the stored hashes requires the Node's database, which is host-administrator compromise and outside the guarantee (spec section 19).
- A lost slip: the invigilator re-issues a code on the Node. The new hash replaces the old one on that Node; the event records who and why.

### 3. One active client per candidate

Sign-in binds the candidate's attempt to one server-side session on one registered workstation (ADR-020). A second sign-in while that session is active is refused. Moving to another workstation is an invigilator action: it revokes the old session, records the reason, and issues a single-use continuation for the candidate. Any later request from the old client is refused and recorded.

### 4. Staff on a Node

- **Roles** use the existing model. Each `ExamSession` has a `LearningContext` of kind `exam_session`; staff hold `RoleAssignment` rows in that context. `ExamInvigilator` exists already. One role is added: `ExamSupervisor`, for the school leader — may view the session, its reports and its record, and confirm the session record; may not change a response, a deadline or a submission.
- **Accounts.** A staff member named in an exam package becomes, on import, a Node `Account` with an **unusable password**, carrying only `public_id` and display name. `exam` creates these rows and assignments through public functions of `identity`, never by writing identity models (ADR-011).
- **Authentication** on the Node uses a session-scoped staff access code, issued and stored exactly like a candidate's: generated on Central, shown once, hash in the encrypted package, valid for that session's window on that Node. No Central password or password hash is ever placed in a package; the package builder's allow-list and a test enforce it (invariant 14).
- **Authorization** always goes through `identity.policies.can(actor, action, resource, context)`. The exam actions — opening a session, releasing the paper, granting extra time, moving a candidate, pausing, collecting, viewing reports, exporting the dossier — are added to the role table. A test covers every cell of role × action × session, including that an assignment in session A grants nothing in session B (R08).
- A `NodeAdministrator` imports packages and maintains the Node but holds no exam role by default: the application does not let that account read a paper or change an attempt. This is an application rule, not a defence against the host's root user.

### 5. On Central

Planning an exam, freezing a version, building a roster and building a package are actions in the same policy table, granted to Central accounts through role assignments in the relevant context. Central accounts keep their normal passwords; those never leave Central.

### 6. Personal data

- What reaches a Node: the roster fields of point 1 and staff display names, inside the encrypted package.
- What returns to Central: candidate `public_id`s, never names.
- The inventory of personal data, its purpose, who may see it, the retention period and deletion after it are backlog E20 (R42). Deletion is an explicit operation with a record, never a silent purge.

### 7. Learning is unchanged

Guest learning still needs no account. Nothing here changes `Learner`, `AnonymousLearner` or the learning pages.

## Alternatives considered

- **Candidates sign in with a school account.** Rejected for the first scope: it needs accounts for every pupil on Central and a way to authenticate them on an offline Node, which is what invariant 14 forbids doing by copying passwords.
- **Codes generated on the Node by the invigilator.** Kept only for re-issue. Generating all codes on Central lets the school print slips before the day and keeps the Node step-free at the start of the session.
- **Invigilators use their Central password on the Node.** Forbidden by invariant 14.

## Consequences

- A candidate's identity exists for one session and ends with it; nothing accumulates in a profile.
- The school must print and hand out slips. For a mock session this is one page per class.
- `identity` gains two small public functions (create a passwordless staff account; assign a role in a context) and one role.
- If a later phase needs pupils to keep one identity across tests, that is a new ADR (identity assurance provider, spec section 24).

## Owner decisions

Decided by the Owner on 2026-12-09:

1. A candidate is identified by a per-session exam number and signs in with that number and the session access code. The school's student code is only the optional `external_ref` (question 5 of the requirements document).

Defaults that stand as written unless the Owner changes them:

- The role name `ExamSupervisor` for the school leader.
- Access codes are 8 characters; Central produces the printable slips and the school hands them out.

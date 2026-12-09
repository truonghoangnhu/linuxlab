# ADR-019 — Encrypted Exam Packages, Node Keys and Transport Protection

**Status:** Accepted (2026-12-09), effective on merge of PR #8 under ADR-015 section 1.

## Context

A learning package (`.llpkg`) is signed with Central's Ed25519 key and not encrypted. Its docstring says so on purpose: the signature gives authenticity and integrity, never confidentiality (`linuxlab/publication/package.py`). Answer keys sit readable in `payload.json` under `server.questions`. For lessons that is acceptable. For a test it is not: anyone holding the file can read the paper and the keys before the session.

A Node serves its classroom over plain HTTP on port 8080 in the deployment example (`deploy/caddy/Caddyfile.node.example`). Papers and answers would cross the lab network in clear text.

The Architecture Spec asks for an exam package that is "assigned and preloaded onto a Node, verified and kept locked before an exam session" (section 14.3) and states the limit of that promise: compromise of the Node's root or host administrator is outside the guarantee and must be documented (section 19).

Requirements covered: R07 (the paper cannot be read before opening time, even with the file), R17 (paper and answers encrypted in transit, "per computer"), R41 (important data encrypted), R43 (a dossier signed by the Node).

## Decision

### 1. A separate package type for exams

An exam package is a new type in the `.llpkg` family. Learning packages do not change.

| Member | Content |
| --- | --- |
| `manifest.json` | Public and minimal: package id, type `exam`, exam session `public_id`, target Node id, `unlock_not_before`, hashes, key-wrapping metadata. No question text, no roster |
| `payload.enc` | The encrypted payload: frozen exam version, question content, answer keys and scoring, roster and credential hashes (ADR-018) |
| `signature.bin` | Central's existing package-signing key, over the manifest bytes and the ciphertext |

A Node verifies the signature first and decrypts only a verified package. One package is built per session and per Node.

### 2. Encryption

- The payload is encrypted with a random 256-bit content key under an authenticated cipher (ChaCha20-Poly1305), with the manifest bytes as associated data, so a manifest cannot be swapped onto another payload.
- The content key is wrapped for the target Node: an ephemeral X25519 key agreement with the Node's public encryption key, HKDF-SHA256, then the same authenticated cipher.
- Everything comes from the `cryptography` package, which is already a dependency, in one small module with fixed test vectors. No primitive is written by hand and no dependency is added.

### 3. Node keys

Each Node generates two key pairs locally when it is provisioned:

| Key | Use |
| --- | --- |
| X25519 encryption key | Unwrapping exam packages built for this Node |
| Ed25519 signing key | Signing the session dossier (ADR-017 point 9) |

- Private keys stay on the Node at fixed, root-only paths under `/etc/linuxlab/keys/`, read with the same symlink-refusing loader as the existing key files. The application never exports them.
- Public keys are registered on Central against the Node's registration by an operator command; the operator confirms the fingerprint out of band.
- Rotation registers a new key. Packages already built for the old key stay readable only while the Node still holds the old private key.

### 4. Locked until the session: two locks

**Session unlock code (cryptographic).** The wrapping key is derived from both the key agreement and a session unlock code. Central shows the code to the person responsible for the session when the package is built; that person gives it to the invigilator shortly before the session, by any channel that does not pass through the Node. Without the code nobody on the Node — its administrator included — can decrypt the package. The code is 20 characters of base32 (100 bits), so it cannot be guessed against the file. It is typed once, in the "unlock the paper" action, which writes an `ExamEvent`.

**Time lock (application rule).** The Node refuses to unlock before `unlock_not_before` (the opening time minus a margin, 30 minutes by default) by its own clock, and records each refusal. This is a rule of the software, not cryptography.

After unlocking, the decrypted exam data is in the Node's database, because the session must run with no Internet. From then on it is protected by the application's access control (ADR-018) and by the security of the host.

### 5. What is protected, against whom

| Who | Before unlock | During and after the session |
| --- | --- | --- |
| Someone holding only the package file (USB stick, download, backup of the file) | Protected: cannot decrypt | Protected |
| Someone listening on the lab network | Protected: nothing is sent | Protected by HTTPS (point 6) |
| A candidate's browser | Receives nothing | Receives only that candidate's own variant, never an answer key |
| The Node's administrator or root user | Protected as long as the unlock code is kept from them | **Not protected** — outside the guarantee (spec section 19) |
| Someone who changes the Node's clock | The time lock can be defeated only together with the unlock code | — |
| Central's database administrator | Not protected: Central holds the exams | Not protected |

The session record states these limits in plain words.

### 6. Workstation ↔ Node: HTTPS

- Every exam route on a Node requires HTTPS. The Node's Caddy serves TLS from its own internal certificate authority (`tls internal`) under one fixed name per Node.
- The Node's root certificate is installed once on each lab workstation, as part of workstation setup and later of the exam-mode profile (ADR-020). A workstation that does not trust it shows a browser warning and is not used for a session.
- With `LINUXLAB_CAN_CONDUCT_EXAMS`, exam views refuse a request that did not arrive over TLS; exam session cookies are `Secure`, `HttpOnly` and `SameSite`.
- "Encrypted per computer" (R17) is met by this: each workstation has its own TLS session keys and each candidate sign-in its own server-side session, and a workstation is only ever sent its candidate's variant. No second encryption layer is built above TLS.

### 7. Node ↔ Central

Unchanged: HTTPS with the Node credential for events; an exam package may be fetched over HTTPS or carried as a file. It is the same artifact either way (spec section 12.5).

### 8. Records

Import, verification, every unlock attempt and its outcome, and every view or export of a paper by a staff account write an `ExamEvent` (R07).

### 9. Backups

A database backup of a Node that holds exam data contains papers, answer keys and roster data. Such a backup must be encrypted before it leaves the Node. The procedure and its check belong to the operator documentation and backlog E20; the application adds no backup tool of its own.

## Alternatives considered

- **Encrypt to the Node key only, no unlock code.** Simpler for the school, but the Node's administrator could open the paper as soon as the package arrives. Not chosen: the Owner keeps the unlock code.
- **Central releases the key online at opening time.** Rejected: a session must start with no Internet (invariant 11).
- **Rely on disk encryption of the Node alone.** Rejected: it does not protect the package file in transit or on a USB stick, and not against the logged-in administrator.
- **An application-level encryption layer per workstation above TLS.** Rejected: key handling in page JavaScript adds risk without protecting against anything TLS does not.

## Consequences

- Provisioning a Node gains two steps: generating its keys and registering the public keys on Central.
- Running a session gains one step: the invigilator types the unlock code. If the code is lost, an authorized person reads it again on Central; if that is impossible, the school falls back to its paper procedure.
- Each lab workstation needs the Node's root certificate. This is the main practical cost and is tried at the familiarization lesson before the mock session.
- The package builder for exams lives in `publication` beside the existing builder; `exam` supplies the payload through a public function and never touches key material.

## Owner decisions

Decided by the Owner on 2026-12-09:

1. The session unlock code is kept (point 4), including for the mock session.

Defaults that stand as written unless the Owner changes them:

- Point 6 is LinuxLab's reading of "encrypted per computer". How the school and the education department read it is still to be asked (question 3 of the requirements document).
- The margin for `unlock_not_before` is 30 minutes.

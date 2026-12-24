# The session dossier: the record of an exam session, signed by the Node

After an exam session is closed, the Node can export its **dossier**: one
archive that holds everything needed to answer, later and without the
Node's database, "what was the paper, what did this candidate answer, and
is this the right score?" (requirement R43). This page covers the Node's
signing key, exporting, verifying, reading one candidate, and comparing a
dossier with what Central received.

How results travel to Central is in [exam-results.md](exam-results.md);
the exam package and the Node's other key are in
[exam-packages.md](exam-packages.md).

## Once per Node: the dossier signing key

LinuxLab ships no key-generation command. The Node's dossier signing key
is an unencrypted Ed25519 private key in PEM PKCS#8 form at the fixed path
`/etc/linuxlab/keys/dossier-signing.key` (mode `0600`, a regular file, not
a symlink). Create it on the Node; it never leaves the Node:

```
sudo install -d -m 0750 -o linuxlab -g linuxlab /etc/linuxlab/keys
sudo -u linuxlab sh -c 'umask 077 && openssl genpkey -algorithm ed25519 -out /etc/linuxlab/keys/dossier-signing.key'
```

Show its public half and fingerprint on the Node:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_exam_dossier key
```

It prints `fingerprint: <64 hex characters>` and the public key in PEM.
Save the PEM part to a file — it is not a secret — and keep a copy with
the school's records: it is what verifies this Node's dossiers. Register
it on Central:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node set-dossier-key <node_uuid> --public-key-file /path/to/node-dossier-key.pem
```

Compare the fingerprint Central prints with the one the Node printed,
over the phone or side by side.

Registering another key for the same Node retires the earlier one.
Central keeps retired keys, so a dossier signed before the change still
verifies there. A retired key cannot be registered again: generate a new
one. Back up the private key as described in
[backup-restore.md](backup-restore.md); a Node that loses it can still
export dossiers after a new key is created and registered, and its older
dossiers remain verifiable with the old public key.

## Exporting a dossier (on the Node)

The session must be closed. The export is done on behalf of the session's
invigilator or the school leader (the `exam.dossier.export` right); give
that person's account by its public id:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_exam_dossier export --session <session_uuid> --actor <account_uuid> --output-dir /path/to/an/existing/directory
```

It needs no Internet. It prints the file it wrote
(`dossier-<session_uuid>-<time>.zip`, readable by its owner only), the
file's SHA-256, the fingerprint of the key that signed it, and the counts.
Write the SHA-256 and the fingerprint in the session's paper record.

The export changes nothing in the session. It adds one entry to the
session's event log, `dossier.exported`, with who exported and the hash of
the manifest; so that entry is in the *next* dossier, not in the one it
describes. Export again after a regrade: each dossier is complete on its
own, and the log shows every export.

### What the archive holds

| File | Content |
| --- | --- |
| `manifest.json` | The session, the Node, the paper's hash, the purpose and the protection level of the session (`"conditions"`), the counts, where the event log ends, and the SHA-256 and size of every file below |
| `signature.json` | The Node's Ed25519 signature over `manifest.json`, the public key and its fingerprint |
| `exam-version.json` | The frozen paper |
| `questions.json` | Every question version the paper names, and every corrected version a regrade used: content, **answer keys**, scoring |
| `roster.json` | The candidates: exam number, name, group, the school's own code if it was supplied |
| `staff.json` | Who held which role in the session |
| `attempts.json` | Each candidate's variant (seed, question order, choice order) and times |
| `submissions.json` | The sealed submissions, each with its content hash |
| `gradings.json` | Every grading: the first one, and each regrade with its reason |
| `events.json` | The whole event log of the session, hash-chained |
| `results.csv` | The result per candidate, for a spreadsheet |
| `README.txt` | What the dossier is and its limits, in Vietnamese |

It holds no access code, no hash of one, no password and no private key.

### What to know before relying on it

- The dossier holds the paper, the answer keys and the candidates' names.
  Keep it as a confidential record and encrypt it before it leaves the
  Node, exactly like a database backup of a Node that holds exam data.
- The signature proves that the Node holding the key exported exactly
  this, and that nothing changed since. It does not prove that the data
  on the Node was right before the export: the Node's root or host
  administrator is outside what the software guarantees.
- A valid signature of an unknown key is worth nothing. Always verify
  against the Node's public key, or compare the fingerprint with the one
  registered on Central.
- The dossier states under which conditions the session was sat
  (`"conditions"` in the manifest, and in plain words in `README.txt`):
  its purpose, `mock` or `graded`, and its protection level, `supervised`
  or `kiosk`. They are set when the session is planned and stored with
  it. `supervised` means registered workstations, invigilators in the
  room and the signals on the invigilator screen; it does **not** mean
  that a candidate was kept from opening another program. `kiosk` means
  that every workstation also presented the credential of the exam-mode
  profile ([exam-mode-kiosk.md](exam-mode-kiosk.md)); the event of each
  sign-in names it. It does **not** prove that the machine was locked
  throughout. The software runs only `mock` sessions, so verification
  reports a `graded` dossier as a problem at either level. A LinuxLab
  from before the `kiosk` level existed reports a `kiosk` dossier as a
  problem too: verify with this version or a later one.
- Events such as a lost focus are signals for the invigilator, not
  evidence of cheating.
- The history of every single save stays in the Node's database. The
  sealed submission in the dossier records how many saves there were and
  the last hash of their chain.

## Verifying a dossier (anywhere, no database)

On any LinuxLab install — the Node, Central, or a machine with only the
code — with the dossier file and the Node's public key:

```
.venv/bin/python manage.py manage_exam_dossier verify /path/to/dossier.zip --public-key-file /path/to/node-dossier-key.pem
```

It checks every file against the manifest, the signature against the
manifest and the key given, the event log against its hash chain and
against the end the manifest states, every variant against its seed,
every sealed submission against its content hash and its sealing event,
every grading **by grading the sealed answers again** from the question
records, and the conditions in the manifest against the ones the event log
recorded when the session began. It ends with `OK: nothing wrong was
found`, or lists each `PROBLEM:` and exits non-zero. A `NOTE:` is not a
problem: it says what the dossier cannot show.

Without `--public-key-file` it still checks everything else and prints
`signature: valid, by a key NOT checked`: compare the `signed by:`
fingerprint by hand before relying on the result.

### The conditions in the manifest and in the event log

The purpose and the protection level are in two places: in the manifest,
as the Node stored them when it exported, and in the event the session
began with — `session.created` for a session planned on that install,
`package.unlocked` for a session that came in an exam package. The two
must say the same. A valid signature by the right key does not settle
that: it says who exported the dossier, not that its contents agree.

| The event log | Result |
| --- | --- |
| Records both values, as the manifest states them | Nothing to report |
| Records another value than the manifest states, or something that is not a purpose or a protection level | `PROBLEM:` naming both sides |
| Records only one of the two | `PROBLEM:` |
| Has no such event, or more than one | `PROBLEM:` |
| Has the event, and it records neither value | `NOTE:` — see below |

On a `PROBLEM:`, keep the dossier as it is and compare it with the
session's paper record and the Node's own event log before using any
result.

The `NOTE:` is what a session planned, or unlocked, before the software
kept these values gives. The upgrade (migration `exam/0013`) set `mock`
and `supervised` on such a session; its event log was not changed. The
values in the manifest are then the Node's stored values, normally
those defaults, and **not proof** of what was decided when the session was
planned: the dossier cannot show that. Look in the paper record. The
format has a limit here: it cannot tell such an old event from a newer one
that should hold the two values and does not, so a `NOTE:` on a session
planned after the upgrade must be investigated.

The same is said in two more places. On Central,
`manage_central_exam_results reconcile` prints the same `NOTE:` and still
compares: it changes neither the comparison nor the exit code. And the
`README.txt` of a dossier exported from such a session begins its part
about the conditions with “Lưu ý: Nhật ký gốc không ghi nhận mục đích và
mức bảo vệ của ca thi. …” and gives the two values as what the Node
stores, not as how the session was run. A `README.txt` without that notice
is no proof either: only verifying the dossier finds a contradiction.

### Dossiers exported by an earlier version

The dossier format and the format of the exam package's content are
numbered independently. The package's content is now format 2
([exam-packages.md](exam-packages.md)). The dossier format is still
version 1, also for dossiers exported before the conditions were stored
with a session.

Such an earlier dossier may state `null` for both the purpose and the
protection level. This version then reports

```
PROBLEM: manifest.json: the conditions of the session are not ones a session is run under: ...
```

and exits non-zero, although the signature is valid and the key is the
Node's. This result does not by itself mean that the archive was tampered
with: it means that the dossier does not say under which conditions the
session ran. Any other `PROBLEM:` in the list is judged on its own.

- Do not read `null` as `mock` and `supervised`. The conditions of a past
  session are not established by today's defaults.
- Keep the original signed archive unchanged, for as long as the school's
  retention procedure says. Never edit it to make it verify.
- If the original Node and its database with the session still exist, a new
  dossier can be exported there with the current software, as above. Keep
  it beside the original, not in its place. It states the values the Node
  stores now and verifies with the `NOTE:` above; it is not proof that the
  conditions were recorded when the session was planned.
- If they no longer exist, the conditions can only come from the school's
  paper record.

## Reading one candidate from a dossier

```
.venv/bin/python manage.py manage_exam_dossier show /path/to/dossier.zip --candidate <exam_number> --public-key-file /path/to/node-dossier-key.pem
```

It rebuilds, from the dossier alone, the paper as that candidate saw it
(questions and choices in the candidate's order), the answer given to
each question, each grading with its score computed again — the first
grading and any regrade, with the reason — and the events about the
candidate. It refuses a dossier that does not verify.

## On Central: what was received, what failed, what is missing

All three read only; nothing is stored or changed.

The results Central holds for a session — by public id, never a name —
with the grading held, marked `initial` or `regrade`:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_results list --session <session_uuid>
```

The received results Central could **not** store, each with the reason
(see [exam-results.md](exam-results.md), "On Central"):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_results failed
```

A Node's dossier against Central's copies:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_results reconcile --dossier /path/to/dossier.zip
```

The dossier must verify and be signed by a key registered for the Node it
names (active or retired); otherwise the command says so and fails. Then
it prints how many submissions the Node sealed, how many Central holds for
the session, and one line for everything that is not simply matched:

| Line | Meaning | First response |
| --- | --- | --- |
| `MISSING` | The Node sealed it; Central does not hold it | On the Node: `manage_node_exam_results queue --session ...`, check the sync worker and its dead letters ([exam-results.md](exam-results.md)) |
| `CONFLICT` | Central holds something else under this submission: another content hash, another Node, or another outcome for the same grading number | Do not requeue. Keep the dossier and the Inbox evidence and investigate the Node |
| `ONLY ON CENTRAL` | Central holds a result of this session that the dossier does not contain | Investigate: the dossier is of another Node or of an earlier state, or the result did not come from this session |
| `NOT STORED` | A received result about one of these submissions failed to store; the reason follows | See `manage_central_exam_results failed` |
| `REGRADED` | The Node regraded after sending: its grading in force is newer than the one Central holds | Expected for now: a regrade is not sent to Central. The dossier is the record of the grading in force |

It ends with `OK: the dossier and Central agree` when every sealed
submission is matched and Central holds nothing more; otherwise it exits
non-zero. A `REGRADED` line alone does not make it fail.

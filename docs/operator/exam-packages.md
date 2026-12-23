# Exam packages: from Central to the exam room

An exam session is planned on Central and conducted on one Node. What the
Node needs to run it (the paper, the answer keys, the roster, the hashes
of the access codes) travels in one encrypted, signed `.llpkg` file of
type `exam` (ADR-019). This page is the operator procedure for that file:
the Node's key, building the package, importing it, and unlocking it in
the exam room.

Two locks protect the content until the session is about to begin:

- the **unlock code**, 20 characters, printed once when the package is
  built and handed to the invigilator on another channel than the file;
- the **time lock**: the Node refuses to unlock earlier than 30 minutes
  before the planned opening time, even with the right code.

The package can only be opened by the Node it was built for: it is
encrypted to that Node's public key.

What this does not protect against: a Node administrator or `root` on the
Node after the package was unlocked, and a database administrator on
Central. Both can read the content (ADR-019, "outside the guarantee").

## Once per Node: the exam encryption key

LinuxLab ships no key-generation command. The Node's exam encryption key
is an unencrypted X25519 private key in PEM PKCS#8 form at the fixed path
`/etc/linuxlab/keys/exam-encryption.key` (mode `0600`, a regular file, not
a symlink, readable by the account that runs LinuxLab). It is created on
the Node and never leaves it. One way to create it with OpenSSL:

```
sudo install -d -m 0750 -o linuxlab -g linuxlab /etc/linuxlab/keys
sudo -u linuxlab sh -c 'umask 077 && openssl genpkey -algorithm X25519 -out /etc/linuxlab/keys/exam-encryption.key'
```

Print the public half and its fingerprint on the Node:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_exam_package key
```

The first line is `fingerprint: <64 hex characters>`; the rest is the
public key in PEM. Save the PEM part to a file, carry it to Central (it is
not secret) and register it for that Node:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node set-exam-key <node_uuid> --public-key-file /path/to/node-exam-key.pem
```

`<node_uuid>` is the Node's registration from `manage_sync_node issue`
(see [sync-operations.md](sync-operations.md)); a Node without an active
registration cannot be given a key. The command prints the fingerprint it
stored. **Compare it with the fingerprint the Node printed**, read out
over the phone or side by side: a package encrypted to the wrong key is
either useless or readable by someone else.

Registering another key for the same Node retires the earlier one.
Packages already built for the earlier key open only while the Node still
holds the earlier private key, so build again after changing the key.

The Node must also know who it is: `LINUXLAB_NODE_ID` and
`LINUXLAB_SYNC_SECRET` in `node.env`, exactly as for sync (see
[configuration.md](configuration.md)). A Node without them refuses to
import an exam package.

## Purpose and protection level of a session

Every session has a purpose and a protection level (ADR-020), set when it
is planned, stored with it, carried to the Node in its package, shown on
the invigilator screen and stated in its dossier
([exam-dossier.md](exam-dossier.md)):

| | Value | Means |
| --- | --- | --- |
| Purpose | `mock` | A trial: its results are not marks |
| | `graded` | Its results count |
| Protection level | `supervised` | Registered workstations, invigilators in the room, signals on the invigilator screen. Nothing keeps a candidate from opening another program |
| | `kiosk` | As above, and every workstation presents the credential of the exam-mode profile ([exam-mode-kiosk.md](exam-mode-kiosk.md)) |

**This version runs only `mock` sessions, at either level.** A `graded`
session is refused at both: it is not planned, not built into a package,
not installed on a Node and not opened. Allowing it takes a later
architecture decision, after the exam-mode profile has been tried in a
real room (ADR-020 point 5). Do not use a session of this version for
marks.

A session keeps the level it was planned at. A Node that is not set up to
check the credentials of a `kiosk` session does not open it. Install this
version on the Node before importing a `kiosk` package: an earlier one
refuses it.

Because the package now carries these two values, its content is format 2.
A Node of this version refuses a package built by an earlier version
(the unlock page gives the reason `install_failed`): build it again on a
Central of this version.

## Before each session: build the package on Central

The session must be planned, its candidate access codes issued, and at
least one invigilator of the session must hold a staff code; otherwise
the command refuses, because nobody could open the session on the Node.

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_exam_package build \
  --session <session_uuid> --node <node_uuid> \
  --opens-at 2027-03-12T08:00:00+07:00 \
  --actor <sign-in name of the teacher who plans the session> \
  --output /path/to/session.llpkg
```

- `--opens-at` is the planned opening time of the session, in ISO form
  **with its zone**. The time lock is set 30 minutes before it.
- `--actor` is the Central account the export is recorded under; it must
  be allowed to plan this session.
- `--output` is never overwritten: the directory must exist and the file
  must not.

The command prints what it built (`Session`, `Node`, `NodeKeyFingerprint`,
`UnlockNotBefore`, `PackageUUID`, `Output`) and one line `UnlockCode:
XXXXX-XXXXX-XXXXX-XXXXX`. **The unlock code is shown only this once.** It
is stored nowhere: not in the database, not in the operations trace, not
in the file. Give it to the invigilator on a channel that does not carry
the package file (on paper, in a sealed envelope, by phone on the day).

If the code is lost, or the opening time changes, build again: every
build makes a new package with a new code. The earlier file and code
become useless once the newer package is imported on the Node.

The package uses Central's package-signing key at the fixed path described
in [configuration.md](configuration.md). The command refuses to run on a
Node profile.

**Known limitation:** no screen lists exam sessions with their `public_id`
yet. Read it read-only with:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py shell -c \
  "from linuxlab.exam.models import ExamSession; \
   print(list(ExamSession.objects.values_list('name', 'public_id')))"
```

## Before each session: import the package on the Node

Carry the `.llpkg` to the Node by any file channel (USB, `scp`); it may
travel days ahead, it stays unreadable. Then:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_exam_package import --file /path/to/session.llpkg
```

The Node verifies the signature against its trust anchor, checks that the
package was built for this Node and for the key it holds, and keeps the
package **locked** (`State: locked`). Nothing of the session is installed
yet: no paper, no roster, no code. The command never asks for the unlock
code.

- Importing the same file again changes nothing.
- Importing a newer package of the same session replaces the locked one.
- `package rejected: the package was built for another Node` or `... for
  another key than this Node holds`: check `--node` and the fingerprints,
  then build again on Central.
- Once a session has been unlocked on the Node, no further package of
  that session is accepted.

## In the exam room: unlock

From a browser on the classroom network the invigilator opens

```
https://<node-name>/exam/unlock/
```

picks the package and types the unlock code. No sign-in is needed on this
page; the code is the authority. Exam pages answer only over HTTPS: the
Node's HTTPS name and the certificate each workstation must trust are set
up once, as described in [node.md](node.md) ("Exam sessions over HTTPS").

- Before the time lock the Node answers that it is too early, whatever
  code was typed.
- With the right code after the time lock, the Node decrypts the package,
  installs the session (paper, roster, staff) in one step, and sends the
  invigilator to the staff sign-in page. Staff named in the package become
  Node accounts **without a usable password**; they sign in with their
  staff code, never with their Central password.
- A wrong code installs nothing and can be tried again.

Every unlock attempt, refused or not, is kept on the Node with its time,
its outcome and the workstation it came from; the typed code is never
stored. When the session is installed, the import, each refusal and the
unlock are written into the session's event log.

If the unlock page reports a configuration problem, check on the Node
that `/etc/linuxlab/keys/exam-encryption.key` and the trust anchor
`/etc/linuxlab/keys/package-signing-public.key` are in place and readable.

## Backup

`/etc/linuxlab/keys/exam-encryption.key` is the only way to open packages
built for this Node. Back it up as described in
[backup-restore.md](backup-restore.md); if it is lost, create a new key,
register it on Central and build the packages again.

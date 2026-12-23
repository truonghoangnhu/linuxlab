# Configuration

LinuxLab is configured entirely through environment variables. Production
values live outside the repository, in `/etc/linuxlab/central.env` or
`/etc/linuxlab/node.env` (mode `0600`, owned by the service account),
loaded by systemd via `EnvironmentFile=`. Never commit a filled-in `.env`
file to Git.

Reference templates: `deploy/env/central.env.example`,
`deploy/env/node.env.example`.

Each setting below is classified as:

- **COMMON** — read on both Central and Node
- **CENTRAL-ONLY** — only meaningful on a Central deployment
- **NODE-ONLY** — only meaningful on a Node deployment
- **SECRET** — never log, echo, or place in release evidence
- **OPTIONAL** — safe default applies if left unset

## Deployment profile

The active profile (`central` / `node` / `test`) is **not** an environment
variable. It is selected by which settings module `DJANGO_SETTINGS_MODULE`
points to:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central
DJANGO_SETTINGS_MODULE=linuxlab.settings.node
```

Each settings module hardcodes its own profile identity and capability
flags (author/import-package/serve-learner-content/receive-sync/run-sync-
worker/plan-exams/conduct-exams) — these capabilities are not
independently configurable through environment variables.

## Core Django settings (COMMON)

| Variable | Default | Notes |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | `django-insecure-local-development-only` | **SECRET.** Generate a unique random value per deployment; restart required after a change. |
| `DJANGO_DEBUG` | `true` | Must be `false` in production. Restart required after a change. |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated hostnames. Must include the real Central/Node public hostname. Restart required after a change. |
| `WAGTAILADMIN_BASE_URL` | `http://localhost:8000` | Must match the public-facing scheme/host learners and editors actually use (the Caddy listener, not the loopback Gunicorn address). Restart required after a change. |

## Database (COMMON)

| Variable | Default | Notes |
| --- | --- | --- |
| `POSTGRES_DB` | profile default (`linuxlab_central_dev` / `linuxlab_node_dev`) | Set explicitly in production; Central and Node must use separate databases and never replicate one into the other. |
| `POSTGRES_USER` | `linuxlab` | |
| `POSTGRES_PASSWORD` | *(empty)* | **SECRET.** Never appears in logs, release evidence, or shell history longer than necessary. |
| `POSTGRES_HOST` | `127.0.0.1` | |
| `POSTGRES_PORT` | `5432` | |

Restart required after any database connection setting change.

## Sync settings (read on both profiles; meaningful only where a Node runs the sync worker or Central receives events)

| Variable | Default | Notes |
| --- | --- | --- |
| `LINUXLAB_SYNC_ENABLED` | `false` | NODE-ONLY in effect. A sync-disabled Node runs fully locally. |
| `LINUXLAB_NODE_ID` | *(unset)* | NODE-ONLY in effect. Issued by Central during provisioning (see [sync-operations.md](sync-operations.md)) — never chosen locally. |
| `LINUXLAB_SYNC_SECRET` | *(unset)* | **SECRET.** NODE-ONLY in effect. Issued by Central during provisioning. Central stores only a password hash of this value, never the plaintext. |
| `LINUXLAB_CENTRAL_URL` | *(unset)* | NODE-ONLY in effect. |
| `LINUXLAB_SYNC_ALLOW_INSECURE_HTTP` | `false` | NODE-ONLY. Leave `false` in production; `LINUXLAB_CENTRAL_URL` must be HTTPS unless explicitly overridden for local development. |
| `LINUXLAB_SYNC_BATCH_MAX_EVENTS` | `100` | OPTIONAL. NODE-ONLY in effect (also enforced by Central on receipt). |
| `LINUXLAB_SYNC_BATCH_MAX_BYTES` | `1000000` | OPTIONAL. NODE-ONLY in effect (also enforced by Central on receipt). |
| `LINUXLAB_SYNC_LEASE_SECONDS` | `300` | OPTIONAL. NODE-ONLY in effect. |
| `LINUXLAB_SYNC_BACKOFF_BASE_SECONDS` | `5` | OPTIONAL. NODE-ONLY in effect. Governs ordinary transient-failure retry timing (exponential backoff with jitter) in the sync worker. |
| `LINUXLAB_SYNC_BACKOFF_CAP_SECONDS` | `3600` | OPTIONAL. NODE-ONLY in effect. Upper bound for the same backoff calculation; must be strictly greater than the base value. |
| `LINUXLAB_SYNC_RETRY_MAX_ATTEMPTS` | `10` | OPTIONAL. NODE-ONLY in effect. Failed delivery attempts allowed per event before it becomes `dead_letter` and needs an explicit requeue (see [sync-operations.md](sync-operations.md)). |
| `LINUXLAB_SYNC_RETRY_MAX_AGE` | `86400` | OPTIONAL. NODE-ONLY in effect. Seconds after an event's first failed attempt beyond which it is no longer retried automatically. |
| `LINUXLAB_REQUIRE_CENTRAL_PROBE_FOR_RELEASE` | `false` | OPTIONAL. NODE-ONLY in effect. When `true`, `diagnose_deployment --mode release` on the Node also requires the read-only Central probe to succeed. |

A sync-enabled Node with missing or malformed sync configuration fails
loudly (the `sync_events` management command refuses to start) rather than
silently running unsynced.

## Operations trace (COMMON, OPTIONAL)

| Variable | Default | Notes |
| --- | --- | --- |
| `LINUXLAB_BUILD_ID` | *(unset)* | A deployment build identifier (for example the deployed git SHA). Appended to the package version in every trace record and incident, so affected versions can be told apart. |
| `LINUXLAB_INCIDENT_INTAKE` | *(unset)* | The person or desk a teacher reports a problem to: a name and how to reach them. Set it **separately on Central and on every Node** (`/etc/linuxlab/central.env`, `/etc/linuxlab/node.env`), then restart the service. Shown on the error page ("Báo cho: …"), stored on every incident, and sent to Central with the Node's operation reports. If unset, the page, the lookup and `manage.py ops_lookup intake` all say "chưa cấu hình đầu mối tiếp nhận" — no contact is invented. Check with `manage.py ops_lookup intake`. |
| `LINUXLAB_OPS_DISPLAY_TIME_ZONE` | `Asia/Ho_Chi_Minh` | Records are stored in UTC; `ops_lookup` also prints times in this zone and reads un-zoned `--from`/`--to` values in it. |

Confirming a bug (`manage.py ops_bug confirm`, Central only) asks GitHub's
public API whether the given number is an open Issue of
`truonghoangnhu/linuxlab`. Central therefore needs outbound HTTPS to
`api.github.com` at that moment and at no other; only the issue number is
sent. Without it bugs stay drafts and everything else keeps working.

See [Khi LinuxLab báo lỗi, tra ở đâu?](khi-linuxlab-bao-loi-tra-o-dau.md).

## Node classroom hostname placeholder

`deploy/env/node.env.example` uses `node.example.invalid` as a placeholder
(the `.invalid` TLD is reserved for examples and never resolves). Replace
it with the Node's real classroom DNS name or LAN IP consistently in
**both** settings, since they must describe the same public endpoint:

```
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,10.10.20.5
WAGTAILADMIN_BASE_URL=http://10.10.20.5:8080
```

`WAGTAILADMIN_BASE_URL` must name the classroom-facing endpoint learners
actually connect to (the Node Caddy listener, e.g. `:8080`), not the
loopback Gunicorn address, and its host must appear in
`DJANGO_ALLOWED_HOSTS`.

## Package signing key and Node trust anchor

Central's `.llpkg` package-signing private key is not a Django setting. It
is supplied out of band, outside the repository and outside the database,
at the fixed path `/etc/linuxlab/keys/package-signing.key` (mode `0600`,
readable by the account that runs `manage_central_package build`). It must
be an unencrypted Ed25519 private key in PEM PKCS#8 form, a regular file,
not a symlink. It is never referenced by `central.env`, never appears in
release evidence or logs, and is never copied to a Node.

Each Node holds only the matching **public** key, as its single trust
anchor, at the fixed path `/etc/linuxlab/keys/package-signing-public.key`
(PEM, a regular file, not a symlink). `manage_node_package verify` and
`import` refuse any package not signed by the corresponding private key.

LinuxLab ships no key-generation command. One way to create the pair on
Central with OpenSSL, then copy only the public file to each Node:

```
sudo install -d -m 0750 -o linuxlab -g linuxlab /etc/linuxlab/keys
sudo -u linuxlab sh -c 'umask 077 && openssl genpkey -algorithm ed25519 -out /etc/linuxlab/keys/package-signing.key'
sudo -u linuxlab openssl pkey -in /etc/linuxlab/keys/package-signing.key -pubout -out /etc/linuxlab/keys/package-signing-public.key
```

## Node exam encryption key

A Node that conducts exam sessions holds one more key, its own: an
unencrypted X25519 private key in PEM PKCS#8 form at the fixed path
`/etc/linuxlab/keys/exam-encryption.key` (mode `0600`, a regular file, not
a symlink). It is created on the Node and never copied anywhere; only its
public half is registered on Central. See
[exam-packages.md](exam-packages.md) for creating and registering it.

## Node dossier signing key

A Node that conducts exam sessions also signs the dossier of each closed
session with its own key: an unencrypted Ed25519 private key in PEM
PKCS#8 form at the fixed path `/etc/linuxlab/keys/dossier-signing.key`
(mode `0600`, a regular file, not a symlink). It is created on the Node
and never copied anywhere; only its public half is registered on Central.
See [exam-dossier.md](exam-dossier.md).

## Node kiosk authority and proxy token

A Node that runs sessions at the `kiosk` level holds three more files in
`/etc/linuxlab/keys/`: `kiosk-ca.key` (an unencrypted EC private key,
mode `0600`) and `kiosk-ca.crt`, which sign the credentials of the
workstations, and `kiosk-proxy.token` (mode `0600`), a secret shared with
the Node's own Caddy, which has it as `LINUXLAB_KIOSK_PROXY_TOKEN`. They
are created on the Node; none is a Django setting. Without them every
other session works as before. See
[exam-mode-kiosk.md](exam-mode-kiosk.md).

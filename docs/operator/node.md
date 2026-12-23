# Node operations

A Node is a local classroom deployment: it runs `linuxlab.settings.node`,
serves learner content from installed packages, records learner
attempts/progress locally, and (when enabled) synchronizes completed
events to Central.

## Readiness

```
GET /healthz    # process liveness only -- no DB query
GET /readyz     # DB connectivity, migration state, profile/config validity,
                 # and (if sync is enabled) sync configuration validity
```

A sync-enabled Node with missing or malformed sync configuration reports
`not_ready` rather than silently running unsynced.

## Package activation and runtime

Node verifies, stages, activates, and rolls back `.llpkg` packages with
one operator command (Node profile only):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_package verify --file /path/to/lesson.llpkg
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_package import --file /path/to/lesson.llpkg
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_package status
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_package activate --package-type learning_path --source-public-id <source_uuid> --package-version <n>
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_package rollback --package-type learning_path --source-public-id <source_uuid>
```

`verify` checks the archive against the Node's trust anchor (the Central
package-signing **public** key at the fixed path described in
[configuration.md](configuration.md)) and changes nothing. `import`
performs the same verification and stages the package (`State: staged`);
it never activates. `activate` is atomic and archives whatever package was
previously active in the same scope; `rollback` returns to that
previously-active package without re-verifying it. `status` lists every
installed package and its state. `<source_uuid>` and `<n>` are the
`Source` and `Version` lines that `verify`/`import` print.

Once a package is active, learners reach it through the normal learner
routes (`/learn/<source>/`, `/learn/<source>/activity/<id>/<version>/`,
etc.) with no operator action required per lesson.

## Local (offline) operation

A Node with `LINUXLAB_SYNC_ENABLED=false` (the default) runs fully
locally: learners can start, attempt, and complete activities with no
Internet connectivity and no dependency on Central being reachable. No
`OutboxMessage` rows are created while sync is disabled, and there is no
automatic backfill of pre-enrollment activity if sync is enabled later.

## Sync worker

The Node → Central sync worker is a **separate process** from the web
process — it never runs as a background thread inside Gunicorn:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events --once   # one flush cycle
DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py sync_events           # continuous loop
```

No reference systemd unit ships for this worker (see
[deployment-systemd-caddy.md](deployment-systemd-caddy.md)) — supervise it
with your own service definition. Full lifecycle, credential handling, and
troubleshooting: [sync-operations.md](sync-operations.md).

## Safe restart

```
backup (see backup-restore.md)
  -> deploy new code
  -> DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py migrate
  -> DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py check
  -> sudo systemctl restart linuxlab-node
  -> curl -f http://<node-host>:8080/readyz
```

Migration is always an explicit step, never automatic at service startup.
An active installed package and any pending sync Outbox survive a restart
— restart does not require re-importing packages or re-provisioning sync.

```
sudo systemctl status linuxlab-node
sudo systemctl restart linuxlab-node
sudo journalctl -u linuxlab-node -n 200 --no-pager
```

## Classroom LAN hostname

Replace the `node.example.invalid` placeholder in `node.env` with the
Node's real classroom DNS name or LAN IP — see
[configuration.md](configuration.md) for the exact settings to update and
why they must stay consistent with each other.

## Exam sessions over HTTPS

Every exam route (`/exam/...`) answers only a request that arrived over
HTTPS. On the plain-HTTP classroom listener (`:8080`) LinuxLab refuses
them with HTTP 403 and tells the reader to use the `https://` address;
lessons keep working on either listener. The cookies of an exam page
(sign-in, form token, workstation) are marked `Secure`, `HttpOnly` and
`SameSite`, so a browser never sends them over plain HTTP.

The Node's Caddy serves HTTPS under the Node's one fixed name from its own
local certificate authority — the `tls internal` site in
`deploy/caddy/Caddyfile.node.example`. No Internet and no public
certificate are needed.

1. In `/etc/caddy/Caddyfile`, replace `node.example.invalid` in the
   `tls internal` site with the name (or LAN IP address) the workstations
   use for this Node, and make sure the same value is in
   `DJANGO_ALLOWED_HOSTS` in `node.env`. Reload Caddy.
2. Caddy creates its certificate authority on first start. Its root
   certificate is the file `pki/authorities/local/root.crt` under Caddy's
   data directory (with the distribution's Caddy package usually
   `/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt`).
   Copy `root.crt` — never `root.key` — to each exam workstation and
   install it as a trusted certificate authority, once, as part of
   workstation setup.
3. Check from a workstation, before the day of the session:

   ```
   https://<node-name>/exam/unlock/
   ```

   must open with no certificate warning. A workstation whose browser
   warns about the certificate does not trust this Node and is not used
   for a session.

Do not add `header_up X-Forwarded-Proto` or `trusted_proxies` to the
Caddyfile, and keep Gunicorn bound to `127.0.0.1` as in the systemd unit:
LinuxLab learns that a request arrived over TLS from the
`X-Forwarded-Proto` header Caddy sets itself, and Caddy discards the one a
browser sends.

Back up Caddy's data directory with the Node's other keys: if the
certificate authority is lost, every workstation needs the new root
certificate. The whole exam-day procedure is in
[exam-packages.md](exam-packages.md). After the session, the signed
record of the session is exported as described in
[exam-dossier.md](exam-dossier.md). For sessions at the `kiosk` level the
Node needs another Caddyfile and a name rather than an address:
[exam-mode-kiosk.md](exam-mode-kiosk.md).

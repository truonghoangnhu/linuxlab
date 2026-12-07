# Central operations

Central is the authoring/publishing side of LinuxLab: it runs
`linuxlab.settings.central`, authors content in Wagtail, receives synced
learner events from Nodes, and is the trust root for `.llpkg` package
signing.

## Readiness

```
GET /healthz    # process liveness only -- no DB query, returns quickly
GET /readyz     # DB connectivity, migration state, profile/config validity
```

`/readyz` returns `{"status":"ok"}` (HTTP 200) when ready, or
`{"status":"not_ready"}` (HTTP 503) otherwise. It never runs migrations or
mutates state, and the response body deliberately carries no diagnostic
detail — check the sanitized application log for the reason (see
[troubleshooting.md](troubleshooting.md)).

## Content publication (Wagtail editorial workflow)

Editors author and revise `LearningPathPage` / `ModulePage` / `LessonPage`
content through the normal Wagtail admin at `/admin/`. This is Wagtail's
own page-revision workflow and is editorial state, not a LinuxLab
published version — a Wagtail "published" page revision is not yet an
immutable `PublicationSnapshot`.

## Package publication and build

Turning authored content into a signed `.llpkg` is two explicit operator
steps (Central profile only):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_package publish --learning-path <learning_path_uuid>
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_central_package build --learning-path <learning_path_uuid> --version <n> --output /path/to/lesson.llpkg
```

`publish` creates a new immutable `PublicationSnapshot` of the
`LearningPathPage` whose stable `public_id` is `<learning_path_uuid>` and
prints its `Version`. `build` signs exactly that published version with
the package-signing private key at the fixed path described in
[configuration.md](configuration.md) and writes the archive to `--output`.
`build` never overwrites: the output directory must already exist and the
output file must not. Both commands refuse to run on a Node profile.

Transfer the `.llpkg` to the Node by any file channel (USB, `scp`); the
Node verifies the signature against its own trust anchor before importing
it — see [node.md](node.md).

**Known Phase 1 limitation:** there is no admin screen for the two inputs
these commands depend on. A `LearningPathPage`'s `public_id` is not shown
in the Wagtail editor, and assessment Questions and ActivityDefinitions
have no admin UI at all — they are created and published only through the
service functions in `linuxlab.assessment.services` and
`linuxlab.activities.services` (for example from `manage.py shell`). Read
a path's `public_id` read-only with:

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py shell -c \
  "from linuxlab.content.models import LearningPathPage; \
   print(list(LearningPathPage.objects.values_list('title', 'public_id')))"
```

## Node registration lifecycle

Central issues, rotates, and revokes each Node's sync bearer credential
through a management command (Central profile only):

```
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node issue --name "Lab A"
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node rotate <node_uuid>
DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py manage_sync_node revoke <node_uuid>
```

`issue` and `rotate` print the Node UUID and the plaintext bearer secret
**exactly once** — capture it immediately and transfer it to the Node's
`node.env` out of band. Central stores only a password hash of the
secret and cannot display it again. `rotate` has no grace window: the
previous secret stops authenticating the moment the command succeeds, so
update the Node's `LINUXLAB_SYNC_SECRET` right away. `revoke` disables the
Node's registration immediately.

See [sync-operations.md](sync-operations.md) for the full sync lifecycle,
including how a revoked/rotated credential shows up operationally on the
Node side.

## Safe restart and recovery

```
backup (see backup-restore.md)
  -> deploy new code
  -> DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py migrate
  -> DJANGO_SETTINGS_MODULE=linuxlab.settings.central .venv/bin/python manage.py check
  -> sudo systemctl restart linuxlab-central
  -> curl -f https://<central-host>/readyz
```

Migration is always an explicit step run before restarting Gunicorn —
never automatic at service startup (`deploy/systemd/linuxlab-central.service`
deliberately has no `ExecStartPre` migration line). A restart is not safe
to consider complete until `/readyz` confirms `{"status":"ok"}`.

```
sudo systemctl status linuxlab-central
sudo systemctl restart linuxlab-central
sudo journalctl -u linuxlab-central -n 200 --no-pager
```

## HTTPS

Central production traffic is HTTPS, terminated by Caddy in front of
loopback Gunicorn — see
[deployment-systemd-caddy.md](deployment-systemd-caddy.md).

# Exam mode on workstations and sessions at the `kiosk` level

For the person who looks after the computer room. It covers the exam-mode
profile of a workstation (`deploy/exam-mode/`), the credential each
workstation gets from the Node, and what to do before, during and after a
session at the `kiosk` protection level (ADR-020).

> **Not for tests that give marks.** The software refuses every `graded`
> session, at every protection level, until a later architecture decision
> allows it (ADR-020 point 5). Everything here is for `mock` sessions.
>
> **Tried so far in a virtual machine only**, not on real computers. Go
> through the [checklist](#acceptance-checklist-on-a-real-workstation) on
> one real workstation of each model before you rely on it.

## What it does, and what it does not

While exam mode is on, a workstation shows one browser, full screen, with
the exam pages of one Node and nothing else:

- the desktop, its login screen, other sign-ins and other terminals are
  stopped; the keyboard has no Ctrl, Alt, function or media keys to open
  anything with (Ctrl+Alt+F8 asks for the exit code);
- a USB device other than a keyboard, mouse or hub is not let in, also
  one plugged in before or during the test;
- every display connector but one is switched off;
- SSH and the usual remote-control services are stopped, and the network
  carries HTTPS to the Node and nothing else, in either direction, but for
  [four named exceptions](#what-the-network-still-carries);
- a power cut or a restart leads back into exam mode, until the time you
  set, at the latest after `max_hours`. A machine is never locked for good.

The Node lets a candidate sign in and work in a `kiosk` session only on a
workstation that is registered **and** presents a credential in force.

It does **not** protect against:

- somebody with administrator rights on the workstation, or who starts it
  from another medium: set a firmware password, start only from the
  internal disk, and protect the boot menu;
- an HDMI splitter or a camera pointed at the screen, a phone, or another
  person: the software cannot see them, invigilators can;
- a keyboard that is really a computer, and Bluetooth devices paired
  before (switch Bluetooth off in the firmware);
- built-in memory-card readers that are not USB devices. A card in one is
  not mounted or shown, but the reader is not switched off.

A credential shows that the profile was installed on that machine. It is
not proof that the machine is locked at this moment. That is why
`status`, and a look at every screen, stay part of the procedure.

### What the network still carries

These, and no others. Nothing here can be widened in the configuration,
except by naming a time server:

| Exception | Why | Limit |
| --- | --- | --- |
| Loopback | Programs of the machine itself | Never leaves the machine |
| DHCP (UDP 68 to 67) | Without it the machine loses its address in a long session | Only these two ports |
| IPv6 neighbour discovery | IPv6 does not work without it | Only when the Node or a time server has an IPv6 address |
| NTP (UDP 123) | Only if the room needs it | **Off unless you name servers.** Only the addresses in `ntp_servers` |

Leave `ntp_servers` empty if you can: deadlines run by the Node's clock,
and the precheck refuses a workstation whose clock is more than two
minutes off. If you need it, name a time server of the school's own that
the administrator has approved, not one on the Internet: a test must work
without Internet, and every address named here is one more that the
machine may talk to.

## Requirements

| | |
| --- | --- |
| Workstation | Ubuntu 24.04 LTS, 64-bit PC. Other systems were not tried and are not claimed to work |
| Browser | Google Chrome or another Chromium from a `.deb` package. The `chromium-browser` of Ubuntu is a snap and does **not** work |
| Packages | `cage nftables libnss3-tools openssl kbd procps` |
| Hardware | A graphics card with a kernel (KMS) driver; one display; a wired US-layout keyboard |
| Network | The Node at a fixed address on the classroom network. No Internet |
| Not together with | `usbguard` |
| Node | Exam sessions over HTTPS working ([node.md](node.md)), reached by a **name**, not by an address |

## Once on the Node

1. Migrate the database as with every update, then create the authority
   that signs the credentials, and the token by which LinuxLab recognises
   its own Caddy:

   ```
   sudo -u linuxlab sh -c 'umask 077 && openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out /etc/linuxlab/keys/kiosk-ca.key'
   sudo -u linuxlab openssl req -x509 -new -key /etc/linuxlab/keys/kiosk-ca.key -days 1825 -subj "/CN=LinuxLab kiosk CA" -out /etc/linuxlab/keys/kiosk-ca.crt
   sudo -u linuxlab sh -c 'umask 077 && openssl rand -hex 32 > /etc/linuxlab/keys/kiosk-proxy.token'
   ```

2. Give Caddy the certificate (not the key) and the token:

   ```
   sudo install -m 0644 /etc/linuxlab/keys/kiosk-ca.crt /etc/caddy/linuxlab-kiosk-ca.crt
   sudo sh -c 'umask 077 && printf "LINUXLAB_KIOSK_PROXY_TOKEN=%s\n" "$(cat /etc/linuxlab/keys/kiosk-proxy.token)" > /etc/caddy/linuxlab-kiosk.env'
   sudo install -d /etc/systemd/system/caddy.service.d
   printf '[Service]\nEnvironmentFile=/etc/caddy/linuxlab-kiosk.env\n' | sudo tee /etc/systemd/system/caddy.service.d/linuxlab-kiosk.conf
   ```

3. Replace the Caddyfile by `deploy/caddy/Caddyfile.node-kiosk.example`,
   with your Node's name in it, and restart Caddy:

   ```
   sudo systemctl daemon-reload && sudo systemctl restart caddy
   ```

4. Check:

   ```
   DJANGO_SETTINGS_MODULE=linuxlab.settings.node .venv/bin/python manage.py manage_node_kiosk_credential check
   ```

Sessions at the `supervised` level go on as before. Browsers without a
credential, the invigilators' for example, still open every page.

Back up the three files as described in
[backup-restore.md](backup-restore.md). None of them ever goes to a
workstation except as part of the certificates issued below.

## Once on every workstation

1. Install the packages and the browser. Copy to the machine: the
   directory `deploy/exam-mode/`, and Caddy's root certificate `root.crt`
   ([node.md](node.md)).
2. Copy `exam-mode.conf.example` and fill in the Node's name and address
   and **this machine's own label**, for example `M12`.
3. Install. It asks for an exit code of at least 10 characters. Only the
   person in charge of the room knows it, not the invigilators' or
   candidates' codes; the machine keeps a salted hash.

   ```
   cd deploy/exam-mode
   sudo ./linuxlab_exam_mode.py install --config /path/to/M12.conf --node-root-certificate /path/to/root.crt
   ```

   The machine works as before: nothing is started or locked. Running
   `install` again with changed files updates it (`--keep-exit-code` does
   not ask again).

   `install` never writes over anything that is not the profile's: if a
   file, a masked unit or an account of the same name is there already, or
   if somebody changed a unit of the profile, it names it and changes
   nothing. Put your own additions into files of their own, for example a
   drop-in `linuxlab-exam-kiosk.service.d/override.conf`.
4. Make the credential. The private key is drawn on the workstation and
   never leaves it; only the request (`.csr`) goes to the Node.

   ```
   sudo linuxlab-exam-mode request --output .          # on the workstation: M12.csr
   manage.py manage_node_kiosk_credential issue --csr M12.csr      # on the Node: M12.crt
   sudo linuxlab-exam-mode credential M12.crt          # on the workstation
   ```

   `issue` takes many `--csr` files at once, and `--days` (365 unless
   given, at most 825). Neither file is secret, but check that each
   request comes from the machine it names: whoever can have a request
   signed has a credential.

## Credentials: list, revoke, replace

On the Node, with no Internet:

```
manage.py manage_node_kiosk_credential list
manage.py manage_node_kiosk_credential revoke --workstation M12 --reason "Machine stolen"
manage.py manage_node_kiosk_credential issue --csr M12.csr --replace-reason "Disk replaced"
```

- A revoked or replaced credential stops counting at the next request,
  also in the middle of a session. The answers saved so far stay.
- Replacing revokes the earlier one in the same step. A workstation has
  one credential in force at most; the list keeps them all.
- Renew before the end date: `list` shows it, and the precheck refuses a
  credential that has ended.
- Revoke when a machine is lost, given away or reinstalled.

## Before a session

The session must be planned at the `kiosk` level on Central; its package
carries that to the Node ([exam-packages.md](exam-packages.md)). The Node
never changes a level: a `kiosk` session it cannot check credentials for
is not opened, and nobody can turn it into a `supervised` one.

1. The invigilator unlocks the session as usual. Its id is the long
   identifier in the address of the pages, `https://<node>/exam/<id>/…`.
2. On each workstation, have people save their work and sign out, then:

   ```
   sudo linuxlab-exam-mode precheck --session <id>
   ```

   It changes nothing and lists everything in the way: a second display,
   a USB stick in use, a credential that ended or was revoked, a Node that
   does not answer, a clock that is wrong, somebody still signed in.
3. Turn exam mode on. `--hours` counts from now and must cover the whole
   session; 4 unless given.

   ```
   sudo linuxlab-exam-mode activate --session <id> --hours 3
   ```

   `--close-sessions` closes the sign-ins that are left, **and with them
   unsaved work**. Your own counts too, so you need it whenever you are
   signed in there yourself, also over SSH; that connection then drops, as
   it should.
4. Each screen must now show the sign-in page of the session. The first
   time, it says that the machine is not registered: the invigilator
   follows the link there, signs in, and enters **the same label** as in
   the configuration.
5. For a full check on one machine, `status` tells whether every rule
   holds. It needs a terminal, so run it on a test machine, or read it in
   the journal after the session: `journalctl -u 'linuxlab-exam*'`.

## During a session

| What happens | What to do |
| --- | --- |
| The screen says "MAY DANG TAM KHOA" with a reason | A rule does not hold and could not be put right. It is looked at again about every 15 seconds. If it stays, move the candidate to a spare machine |
| The screen went dark, then "MAY DANG TAM KHOA … no display" | Some monitors count as unplugged while they are switched off. Switch it on |
| The page says why the machine is refused | A credential or registration problem: use a spare machine now, look into it later |
| The page says the Node cannot verify | The fault is on the Node, not on the machine. Run `manage_node_kiosk_credential check` there. Answers wait in the page; do not close it |
| The browser crashed | It comes back by itself in a few seconds, with the test as it was |
| Power cut or restart | Switch on again. The machine returns to the test by itself |
| The Node is unreachable | The page keeps trying to save. Bring the Node back; the deadline runs by the Node's clock, and an invigilator can grant time |
| The browser does not come back, a keyboard plugged in now does nothing, or the test is still there after the time that was set | The machine may have lost its record of the exam. Then nothing checks it any more and **exam mode does not end by itself**. Move the candidate to a spare machine if the test is not over, and type the exit code at Ctrl+Alt+F8. See "After a session, and recovery" |
| The candidate is asked to sign in again and refused | "Cho đổi máy" on the invigilator screen, then sign in again |

Every refusal is in the event log of the session with its reason, and
whether the fault was in the machine's credential or in the Node's
configuration. It is not evidence of cheating and nothing follows from it
by itself.

**Spare machine.** Prepare it like every other: profile, credential, label
of its own, exam mode on for the same session, registered. The
invigilator presses "Cho đổi máy" with a reason and the candidate signs in
there. A spare without a credential is refused; it is never let in at a
lower level.

## After a session, and recovery

- Press **Ctrl+Alt+F8**, type the exit code. The machine is restored and
  returns to its login screen. Ctrl+Alt+F7 goes back to the test. After a
  wrong code the next try takes longer each time.
- Or do nothing: exam mode ends by itself at the time that was set, as
  long as the machine has its record of the exam,
  `/var/lib/linuxlab-exam/state.json`.
- **If that file is lost or damaged during an exam** (a failing disk,
  somebody deleting it), the check every 15 seconds stops working. The
  rules that are in force stay, but none that is changed is put right, a
  browser that crashes does not come back, and exam mode does not end by
  itself. The screen does not say so. A machine that is still in the test
  after the time that was set is a sign of it. Type the exit code at
  Ctrl+Alt+F8, or run `sudo linuxlab-exam-mode deactivate`: both work
  without the file. So walk past the machines after every session, and do
  not count on the clock.
- If something cannot be restored, `deactivate` names it and keeps the
  record of how the machine was; nothing is forgotten before the machine
  is seen to be back to normal. As long as the exam screen is there, it is
  tried again every 15 seconds. Otherwise put right what is named and run
  `sudo linuxlab-exam-mode deactivate` again, as often as you like: what
  is done already is not done twice, also when a full disk kept one of
  the two records from being written. `status` tells whether it is
  finished; until then neither `activate` nor `uninstall` starts.
- On a machine where exam mode is not on, `deactivate` changes nothing and
  says so. A mask, a udev rule or a firewall table of your own stays, also
  if it has the name that exam mode uses, whether you made it before the
  exam or after. Only while an exam is on do these names belong to exam
  mode: `systemctl mask --runtime` of `autovt@.service` and
  `ctrl-alt-del.target`, `/run/udev/rules.d/70-linuxlab-exam.rules`,
  `table inet linuxlab_exam`. Do not change them then.
- If the record of how the machine was is lost or damaged, `status` says
  so and `deactivate` still gets the machine out. It then names what it
  could not tell from your own settings and left as it is: restart the
  machine once. If you had chosen a default target of your own, set it
  again.
- If the browser cannot be stopped, the machine stays closed on purpose,
  without its credential. Switch it off and on: that it starts normally is
  put right before anything else. Then sign in and run `deactivate` once
  more.
- Every service that ran before is started again, also one started by
  hand. If one is named that does not start any more, repair it, or
  `systemctl mask` it if you no longer want it, and run `deactivate`
  again.
- If all else fails: restart, and in the boot menu add
  `systemd.unit=multi-user.target` to the kernel line. Sign in as the
  administrator and run `sudo linuxlab-exam-mode deactivate`.

Programs of a signed-in user are not among them: whoever was signed in
signs in again. What exam mode changes is either gone after a restart or written down
before the change, in `/var/lib/linuxlab-exam/state.json`. It touches no
user's files, no existing firewall rules, no login settings and no system
certificate store.

## Uninstall

```
sudo linuxlab-exam-mode uninstall
```

removes what `install` brought, by the list it kept in
`/var/lib/linuxlab-exam/installed.json`: the program, its units, the kiosk
user, the configuration, the key and the certificate, and the directories
it made if they are empty. Everything else stays:

- packages and the browser;
- your own files, also those whose names begin with `linuxlab-exam`, and
  `/etc/linuxlab-exam/kiosk.env` if you made one;
- a unit of the profile that was changed after installation. `uninstall`
  names it; delete it yourself if you do not need it.

If it reports a failure, put that right and run it again. Then revoke the
credential on the Node.

## Common errors

| Message | Cause |
| --- | --- |
| `a browser from a snap is not supported` | Install the `.deb` of the browser and name its path in the configuration |
| `the Node refuses this workstation (HTTP 403)` | Credential missing on the Node, revoked or ended: `list` on the Node |
| `the Node refuses this workstation (HTTP 503)` | The Node's own set-up: `check` on the Node, and that Caddy has the token |
| `there is a firewall table inet linuxlab_exam already`, `there is a file /run/udev/rules.d/70-linuxlab-exam.rules already` | It is not exam mode's. Rename yours |
| `exam mode did not end completely` | Run `deactivate`; it names what is in the way |
| `the Node does not answer over HTTPS as expected` | Wrong name or address in the configuration, another root certificate, or the credential was signed by another authority |
| `the Node does not hold this session` | Not unlocked yet, or a wrong id |
| `exactly one display must be connected` | Unplug the other, also a projector. On a laptop with a second screen, close neither: unplug it |
| `nothing was changed: this is not the profile's own` | Something of the same name is there already. Move the files it names away, or rename the account, then `install` again |
| `exam mode did not end completely` | An earlier `deactivate` failed half-way: run it again |
| The screen stays black | The compositor does not get along with the graphics driver: `journalctl -u linuxlab-exam-kiosk`. Try `WLR_RENDERER=pixman` in `/etc/linuxlab-exam/kiosk.env` |
| A page of the browser instead of the test | The browser does not read the policy: `browser_policy_dir` must be the directory of exactly this browser |

## Acceptance checklist on a real workstation

One machine of each model, with a session made for the purpose. Every line
must hold. Note the model, the date and who looked.

- [ ] `precheck` refuses with a second display attached, with a mounted
      USB stick, and with somebody signed in; afterwards it says `OK`.
- [ ] After `activate` only the sign-in page of the session is visible.
- [ ] Alt+Tab, Alt+F4, the Super key, Ctrl+T, Ctrl+N, Ctrl+W, F1, F11, F12,
      Shift+Esc, Ctrl+Alt+F1 to F6, Ctrl+Alt+Del and the media keys open
      nothing; the right mouse button shows no menu.
- [ ] A USB stick, a phone and a USB network adapter plugged in now do
      nothing. A second keyboard and a mouse work.
- [ ] A display plugged into each free connector stays dark.
- [ ] From another computer `ssh`, a remote desktop and `ping` get no
      answer; and whatever remote-control program the school uses does
      not connect.
- [ ] With the classroom's Internet unplugged, sign-in, saving and
      handing in work.
- [ ] A restart, and pulling the plug in the middle of a test, lead back
      to the test with the answers saved before.
- [ ] After revoking the credential on the Node, the next answer is
      refused; a spare machine takes the candidate over.
- [ ] A machine without the profile cannot sign a candidate in.
- [ ] A wrong exit code does nothing; the right one restores the desktop,
      the USB stick, the second display, the network and SSH.
- [ ] With `--hours 1` and nobody touching it, the machine is back to
      normal after an hour.
- [ ] After the exit code, and again after `deactivate` a second time, the
      login screen, SSH and every service that ran before are there.
- [ ] Put a file of your own beside the profile, such as
      `/etc/systemd/system/linuxlab-exam-room-monitor.service`.
      `uninstall`, then a restart: the machine is as before, and your file
      is still there.

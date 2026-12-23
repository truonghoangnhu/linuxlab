# Exam mode (Phase 2 E19): design, threat model and evidence

Requirement R31; ADR-020 points 1, 3, 4, 5, 6; ADR-019 points 6 and 7. The
operator's side is `docs/operator/exam-mode-kiosk.md`.

## Parts

| Part | Where | Does |
| --- | --- | --- |
| Workstation profile | `deploy/exam-mode/` | **Enforces** the rules on the operating system. Outside Django; never commanded by it |
| Trust boundary | `deploy/caddy/Caddyfile.node-kiosk.example` | Verifies possession of the client certificate; hands its fingerprint on, beside a token |
| Credential | `linuxlab/exam/kiosk.py`, `ExamKioskCredential`, `manage_node_kiosk_credential` | Issues, revokes, replaces; **verifies** what a request presents |
| Admission | `exam/access.py`, `exam/views.py`, `exam/sessions.py` | Refuses a `kiosk` session to a machine that does not meet the level |

How ADR-020 is read, as decided by the Owner on 2026-12-23 after the first
review:

- *"ships no agent"* (point 1): a systemd timer and oneshot services that
  carry out local policy are accepted, as long as nothing is added that
  controls the machine from elsewhere or takes orders from the Node. The
  profile has no listening port and does not contact the Node except
  through the browser and the administrator's own `precheck`.
- *"issued by the Node's certificate authority or an equivalent"* (point
  6): a separate authority for these credentials is accepted. Caddy's own
  authority signs the Node's server certificate; a workstation key signed
  by it would be trusted for more than it should.
- The network exceptions listed below are accepted; NTP is off unless
  configured.
- `graded` stays refused at both levels, and R31 is not closed before
  acceptance on real hardware.

## Three states, kept apart

1. **Registered**: a cookie and a label (`ExamWorkstation`). Says which
   machine.
2. **Credentialed**: a certificate in force for that label. Says the
   profile was installed there by somebody the Node's administrator
   trusted.
3. **In exam mode**: only the workstation knows. The credential is tied to
   it as far as an operating system can: the private key is readable by
   root only, and the browser gets it, in a store under `/run`, when the
   kiosk starts and every rule holds; when a rule stops holding and cannot
   be put right, the kiosk is stopped and the store is gone. This is not
   remote attestation and is not described as such anywhere.

## Threat model

In scope: a candidate with an ordinary exam account, at a machine the
school manages, without administrator rights.

| Threat | Answer | Left over |
| --- | --- | --- |
| Opens another program, switches to one | Everything but the kiosk is stopped; one-program compositor; a keyboard map that lists the keys an exam needs; browser policy | Defects of the browser or the compositor |
| USB storage, before or during | Devices are not authorized unless every interface is an input device or a hub | Bluetooth; card readers that are not USB; a device posing as a keyboard and typing |
| Second display, before or during | Precheck; all other connectors forced off; looked at again on every change | Splitters and cameras |
| Remote control | Services stopped and in conflict with the target; no packet in or out but the Node's | Hardware such as a network KVM |
| Network past the Node | nftables, `policy drop`, one address, one port, no DNS | Whatever the Node itself would pass on: it is no proxy |
| Browser or kiosk crashes, power cut | Restarts into the same state; answers are on the Node | Up to the last unsaved answer |
| Credential ended, revoked | Refused at sign-in and at every later request; reason in the event log | |
| Credential copied to another machine | The fingerprint is tied to one label, the label to one registration | Copying both takes administrator rights on the workstation: out of scope |
| Machine without the profile | No certificate: refused. A forged header does not help: only Caddy knows the token, and it overwrites the headers | |
| Machine with the profile, not in exam mode | The key is root's; an everyday browser cannot present it | An administrator can |
| A `kiosk` session run at a lower level | The level cannot be changed; no path lowers it; a Node that cannot verify does not open the session | |
| Machine locked for good | Ends by itself; exit code; boot menu; every step undoable, state written first and forgotten last | |
| Rules lifted while the kiosk still runs | The kiosk is seen to be gone, processes and credential, before the first rule is lifted; otherwise the rules stay | A process the kernel cannot end: restart, the normal target is already set |
| The profile takes the administrator's files for its own | A manifest of what `install` wrote, with digests; `install` refuses on a conflict | |

Out of scope, and said so to operators: the workstation's and the Node's
administrator, physical access to the inside of a machine, boot from
another medium.

## The way back

`deactivate` runs in stages; one begins only when the one before is done
and checked:

1. normal default target; kiosk stopped (unit and processes); credential
   gone;
2. rules lifted: udev, masks, SysRq, USB, displays, `daemon-reload`,
   firewall;
3. the normal target reached and no unit of the profile running;
4. every service, socket, timer and path running that ran before, also
   those the normal target does not bring.

`state.json` (what the machine was like) and `saved.json` (what this start
was like) are deleted after the last stage only. So every stage can fail,
be killed or lose power, and the next run starts from the same record.
What was once done is not done again: a machine that is back at its normal
target is not isolated a second time.

`uninstall` works from `installed.json`, which `install` writes before the
first file. It holds the digest of every file, the directories that were
made, and is deleted last, after the program.

A command whose failure is ignored is one of these: its effect is checked
afterwards (`systemctl stop`, `terminate-user`, `pkill`,
`terminate-session`), the failure is the answer (`is-active`, `pgrep`,
`nft list`, each with the exit codes that count as one), or it changes
nothing that matters (`reset-failed`).

## Network exceptions against ADR-020

ADR-020 says "network limited to the Node". Beside HTTPS to the Node the
firewall passes: loopback; DHCP (without it a machine loses its address in
a long session); IPv6 neighbour discovery, only when an IPv6 address is
configured; NTP, only to servers named in the configuration. Time is
otherwise not synchronised during a test: deadlines run by the Node's clock
(ADR-017), and the precheck refuses a clock more than two minutes off.
Names are not resolved: the browser is given the Node's one address.

## Requirement → implementation → test → evidence

Kinds of evidence: **U** unit test, **I** integration test with database,
**C** static check of a configuration, **V** acceptance in a virtual
machine, **P** on a physical workstation. No line has **P** yet.

| R31, acceptance goal | Implementation | Tests | Evidence |
| --- | --- | --- | --- |
| Only the exam browser | `linuxlab-exam.target`, `-kiosk.service`, `browser_policy` | `test_exam_mode_profile.py`: `…reaches_the_exam_pages…`, `…login_prompt…` | U, C, V |
| No other application | the same, `xkb/symbols/linuxlab-exam` | `…no_keys_for_browser_shortcuts` | C, V |
| No USB storage | `usb_is_allowed`, `apply`, udev rule | `…usb…`, `…plugged_in_during_the_exam…` | U, V |
| No second display | `choose_display`, `apply_display` | `…forced_off`, `…two_displays…` | U, V (virtual connectors) |
| No remote control | `REMOTE_UNITS`, `Conflicts=`, firewall | `…remote_access…`, `…target_stops…` | U, C, V (SSH, xrdp) |
| Only the Node's network | `firewall_rules` | `…lets_out_only…`, `…gone_or_changed…` | U, V |
| Node refuses other machines | `kiosk.py`, `access.py`, `views.py` | `test_kiosk_admission.py`, `test_kiosk_credentials.py` | I, V |
| Works without Internet | no outside dependency | | V: no route but the Node |
| Recovery | `deactivate`, `is_expired`, exit console | `…restores…`, `…fails_at_any_stage…`, `…interrupted_at_any_command…`, `…cannot_be_stopped…`, `…ends_by_itself` | U, V |
| Leaves the machine as it was | `install`, `uninstall`, `installed.json` | `…administrator…`, `…changes_nothing`, `…again_and_again…` | U, V |

## The run in a virtual machine, 2026-12-23

Not part of CI. QEMU 8.2 without hardware acceleration; guest: Ubuntu
24.04 server cloud image (kernel 6.8.0-163) with lightdm, openbox, xterm,
SSH and xrdp added as "the everyday machine"; cage 0.1.5; browser: Chrome
for Testing 159, **not** the Google Chrome package; `WLR_RENDERER=pixman`,
because the emulated processor crashes the software OpenGL driver. Node:
this branch with Gunicorn and Caddy 2.6.2 on the host, the shipped
`Caddyfile.node-kiosk.example`, synthetic candidates. Keys were sent
through an emulated USB keyboard and the screen was read from screenshots.

| Tried | Result |
| --- | --- |
| `install` twice; `request`; `issue`; `credential` | Machine unchanged and running; credential in place |
| `precheck` with a user signed in, wrong session, revoked credential, two displays, mounted USB stick | Refused, each by name |
| `activate` | Desktop, SSH and xrdp gone; sign-in page of the session on the screen; `status`: every rule holds |
| Register the machine, sign in, answer, all in the kiosk | Worked; event carries the credential's id |
| About 40 key combinations, right mouse button | Nothing opened. **The first two runs failed**: browser policy alone left Ctrl+T, F1, Shift+Esc and Ctrl+J working. Hence the keyboard map |
| From the guest: another port of the Node's host, plain HTTP to the Node, an Internet address, DNS, ping | All blocked; HTTPS to the Node 200 |
| To the guest: SSH, RDP, VNC ports | No answer (SSH answered before and after) |
| USB stick plugged in; second keyboard behind a hub | Stick not authorized, no `/dev/sda`; keyboard works |
| Second display connected during the test | Stays disconnected. Without exam mode the same step connects it |
| Firewall flushed, connector released, SSH started, all as root | Noticed and put back at the next look |
| Browser killed with SIGKILL | Back in the test, answers there |
| Machine killed (power cut) | Boots into exam mode and back into the test, answers there; the desktop never started |
| Credential revoked during the test | Next save refused, reason on the page and in the event log |
| Wrong exit code; right exit code | Refused; desktop back, running services identical to before, displays, USB, SysRq and SSH restored |
| Credential file taken away during the test, then given back | Kiosk stopped, reason on the screen, no credential left under `/run`; then the kiosk came back by itself |
| Time over; machine switched on again after its time | Restored by itself; everyday desktop |
| Started with `systemd.unit=multi-user.target`, then `deactivate` | Everyday desktop, SSH back |
| `uninstall` | Nothing of the profile left but empty directories |
| Requests past the workstation: no certificate; forged headers, also spelled with underscores; straight to Gunicorn; a certificate of another authority; plain HTTP | 403; 403; 503; TLS refused; 403 |

### Corrective run, 2026-12-23, after the first review

The same machine and set-up. Failures were injected by a wrapper around
`systemctl` that refuses one command line; unit files of an administrator
(`linuxlab-exam-room-monitor.service`, a drop-in for the kiosk unit, a
service started by hand) were in place before installing.

| Tried | Result |
| --- | --- |
| `uninstall` of the reviewed version `1922d7c` | **Deleted `linuxlab-exam-room-monitor.service`**: the finding, on a real system |
| `install` over that earlier version, which kept no list | Refused, every file and the account named, nothing changed |
| `systemctl stop` of the kiosk fails | Reported; no kiosk process and no credential left; firewall and USB rules still on; record kept; normal default target set |
| `daemon-reload` fails | Reported on the screen; record kept; the timer tries again |
| `isolate` fails | The same; `status` says that exam mode did not end, `activate` and `uninstall` refuse |
| The failure is gone: `deactivate`, three times | Everyday desktop, SSH, xrdp, displays, USB and SysRq back; the later runs change nothing |
| Power cut after a failed `isolate` | Starts to the everyday desktop; `deactivate` then finishes |
| Exit code typed at Ctrl+Alt+F8 | Everyday desktop. **The first run lost `systemd-rfkill.socket`**, which a device had started and the normal target does not bring; since then every running service is recorded and started again. Second run: the same units as before, but for one made with `systemd-run`, which no longer exists once it is stopped; `deactivate` says so |
| `uninstall` with `daemon-reload` failing, then again, then again | Reported, program still there; finished; "not installed". Files, modes and accounts as before installing, plus the administrator's `kiosk.env` and a unit that was changed by hand |

## Not verified

- Any physical workstation: real graphics drivers, HDMI/DisplayPort
  hot-plug, laptops, docking stations, Wi-Fi, firmware keys.
- The Google Chrome `.deb`, whose policy directory and sandbox profile are
  taken from its documentation; GNOME as the everyday desktop.
- TeamViewer, AnyDesk, RustDesk, Veyon and the like by name: only their
  service names are listed; what holds for all of them is the firewall.
- A room of 40 machines at once.

## Open

- Lifting the refusal of `graded` sessions needs an ADR of its own
  (ADR-020 point 5), after a trial on real machines.
- Revocation is known to the Node only. Another Node has its own authority.
- The keyboard map is the US layout.

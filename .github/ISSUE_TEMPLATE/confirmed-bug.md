---
name: Confirmed bug (main record)
about: The ONE main record of a confirmed LinuxLab defect. Create it from `manage.py ops_bug issue-body`.
title: ""
labels: bug
---

<!--
This repository is PUBLIC.

Paste ONLY the output of:   manage.py ops_bug issue-body BUG-XXXX-XXXX
(codes, components, versions, counts).

Do NOT paste: Node ids, school or room names, people's names, operation
codes (OP-…), incident codes (INC-…), triage notes, log lines, screenshots
of the operations lookup. Those stay in the access-controlled lookup.

One defect = one Issue. If an Issue already exists for this defect, do not
open another: link the incident to the existing bug record instead
(manage.py ops_bug link).

After creating the Issue, confirm the bug on Central with its number. The
record is a draft until then; this Issue must be OPEN at that moment:
    manage.py ops_bug confirm BUG-XXXX-XXXX --issue <this issue number>
-->

<!-- paste `ops_bug issue-body` output below -->


## Handling record

Keep this section current; it mirrors `manage.py ops_bug show`.

- Responsible (one person):
- Verified root cause:
- Fixed in (PR / commit):
- Test that proves the fix:
- Deployed and verified in version:

State (tick the latest that is true):

- [ ] confirmed
- [ ] in progress
- [ ] fixed in code — merged, not yet deployed
- [ ] deployed and verified
- [ ] closed

If this defect recurs after closing, reopen THIS issue (the bug record
reopens itself when a matching incident arrives).

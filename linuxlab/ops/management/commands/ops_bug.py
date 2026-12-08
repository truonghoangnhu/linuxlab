"""Incident triage and the bug register, at the command line (ADR-016 s.5).

    manage.py ops_bug triage INC-… [--status …] [--intake NAME] [--cause TEXT]
    manage.py ops_bug open INC-… --title TEXT --owner LOGIN [--feature TEXT] [--issue N]
    manage.py ops_bug show BUG-…|#N
    manage.py ops_bug list [--all]
    manage.py ops_bug assign BUG-… --owner LOGIN
    manage.py ops_bug issue BUG-… --number N        link the main GitHub Issue
    manage.py ops_bug issue-body BUG-…              sanitized text for that Issue
    manage.py ops_bug status BUG-… STATUS [--root-cause …] [--fix …] [--test …] [--deployed …]
    manage.py ops_bug reopen BUG-… --reason TEXT
    manage.py ops_bug link BUG-… INC-… [--adopt-signature]
    manage.py ops_bug split INC-… --reason TEXT [--release-signature]
    manage.py ops_bug merge BUG-A BUG-B --reason TEXT       (A into B)

`triage` works everywhere. Everything else is the bug register and runs on
Central only.
"""

from django.core.management.base import BaseCommand, CommandError

from linuxlab.ops import bugs, lookup, trace
from linuxlab.ops.commands import operator_name, traced_command
from linuxlab.ops.models import BugRecord, Incident


class Command(BaseCommand):
    help = "Triage incidents and keep the bug register (one bug, one GitHub Issue, one owner)."

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)

        triage = sub.add_parser("triage")
        triage.add_argument("incident")
        triage.add_argument("--status", choices=Incident.Status.values)
        triage.add_argument("--intake")
        triage.add_argument("--cause")

        opened = sub.add_parser("open")
        opened.add_argument("incident")
        opened.add_argument("--title", required=True)
        opened.add_argument("--owner", required=True)
        opened.add_argument("--feature", default="")
        opened.add_argument("--issue", type=int)

        sub.add_parser("show").add_argument("bug")
        sub.add_parser("list").add_argument("--all", action="store_true")

        assign = sub.add_parser("assign")
        assign.add_argument("bug")
        assign.add_argument("--owner", required=True)

        issue = sub.add_parser("issue")
        issue.add_argument("bug")
        issue.add_argument("--number", type=int, required=True)

        sub.add_parser("issue-body").add_argument("bug")

        status = sub.add_parser("status")
        status.add_argument("bug")
        status.add_argument("status", choices=[value for value in BugRecord.Status.values if value != "merged"])
        status.add_argument("--root-cause")
        status.add_argument("--fix")
        status.add_argument("--test")
        status.add_argument("--deployed")
        status.add_argument("--note", default="")

        reopen = sub.add_parser("reopen")
        reopen.add_argument("bug")
        reopen.add_argument("--reason", required=True)

        link = sub.add_parser("link")
        link.add_argument("bug")
        link.add_argument("incident")
        link.add_argument("--adopt-signature", action="store_true")

        split = sub.add_parser("split")
        split.add_argument("incident")
        split.add_argument("--reason", required=True)
        split.add_argument("--release-signature", action="store_true")

        merge = sub.add_parser("merge")
        merge.add_argument("source")
        merge.add_argument("target")
        merge.add_argument("--reason", required=True)

    def _incident(self, code):
        from linuxlab.ops.sync_bridge import materialize_received_incidents

        materialize_received_incidents()
        try:
            kind, value = lookup.parse_reference(code)
        except lookup.LookupProblem as exc:
            raise CommandError(str(exc)) from None
        if kind not in ("incident", "uuid"):
            raise CommandError(f"not an incident reference: {code}")
        found = list(lookup.find_incidents(lookup.Filters(incident=str(value), limit=2)))
        if len(found) != 1:
            raise CommandError(f"{'no' if not found else 'more than one'} incident matches {code}")
        return found[0]

    def _bug(self, code):
        try:
            bug = lookup.find_bug(code)
        except lookup.LookupProblem as exc:
            raise CommandError(str(exc)) from None
        if bug is None:
            raise CommandError(f"no bug matches {code}")
        return bug

    @traced_command(component="ops")
    def handle(self, *args, **options):
        action = options["action"]
        actor = operator_name()
        try:
            self._dispatch(action, actor, options)
        except bugs.BugError as exc:
            raise CommandError(str(exc)) from None

    def _dispatch(self, action, actor, options):
        write = self.stdout.write
        if action == "triage":
            incident = bugs.triage_incident(
                self._incident(options["incident"]),
                actor=actor,
                status=options["status"],
                intake_owner=options["intake"],
                cause=options["cause"],
            )
            write(f"{incident.code}: status {incident.status}, intake {incident.intake_owner}")
        elif action == "open":
            bug = bugs.open_bug(
                incident=self._incident(options["incident"]),
                title=options["title"],
                owner=options["owner"],
                actor=actor,
                affected_feature=options["feature"],
                github_issue=options["issue"],
            )
            self._show(bug)
            if bug.github_issue is None:
                write("")
                write("Tiếp theo: tạo MỘT GitHub Issue từ nội dung của `ops_bug issue-body`, rồi gắn số Issue:")
                write(f"  manage.py ops_bug issue {bug.code} --number <N>")
        elif action == "show":
            trace.annotate(action="read", object_type="bug")
            self._show(self._bug(options["bug"]))
        elif action == "list":
            trace.annotate(action="search", object_type="bug")
            queryset = BugRecord.objects.all()
            if not options["all"]:
                queryset = queryset.exclude(status__in=[BugRecord.Status.CLOSED, BugRecord.Status.MERGED])
            for bug in queryset:
                issue = f"#{bug.github_issue}" if bug.github_issue else "-"
                write(
                    f"{bug.code}  {bug.status:<18} phụ trách {bug.owner:<16} Issue {issue:<6} "
                    f"{bug.occurrence_count} lần  {bug.title}"
                )
        elif action == "assign":
            bug = bugs.assign_owner(self._bug(options["bug"]), options["owner"], actor=actor)
            write(f"{bug.code}: phụ trách {bug.owner}")
        elif action == "issue":
            bug = bugs.link_issue(self._bug(options["bug"]), options["number"], actor=actor)
            write(f"{bug.code}: {bugs.ISSUE_URL.format(number=bug.github_issue)}")
        elif action == "issue-body":
            trace.annotate(action="export", object_type="bug")
            write(bugs.issue_body(self._bug(options["bug"])))
        elif action == "status":
            bug = bugs.set_status(
                self._bug(options["bug"]),
                options["status"],
                actor=actor,
                root_cause=options["root_cause"],
                fix_ref=options["fix"],
                test_ref=options["test"],
                deployed_version=options["deployed"],
                note=options["note"],
            )
            write(f"{bug.code}: {bug.status}")
        elif action == "reopen":
            bug = bugs.reopen(self._bug(options["bug"]), actor=actor, reason=options["reason"])
            write(f"{bug.code}: {bug.status} (mở lại lần {bug.reopened_count})")
        elif action == "link":
            bug = bugs.link_incident(
                self._bug(options["bug"]),
                self._incident(options["incident"]),
                actor=actor,
                adopt_signature=options["adopt_signature"],
            )
            write(f"{bug.code}: {bug.occurrence_count} lần xảy ra")
        elif action == "split":
            bug = bugs.split_incident(
                self._incident(options["incident"]),
                actor=actor,
                reason=options["reason"],
                release_signature=options["release_signature"],
            )
            write(f"{bug.code}: còn {bug.occurrence_count} lần xảy ra")
        elif action == "merge":
            bug = bugs.merge_bugs(
                self._bug(options["source"]), self._bug(options["target"]), actor=actor, reason=options["reason"]
            )
            write(f"đã gộp vào {bug.code}: {bug.occurrence_count} lần xảy ra")

    def _show(self, bug):
        write = self.stdout.write
        zone = lookup.display_zone()

        def when(value):
            return f"{value.astimezone(zone):%Y-%m-%d %H:%M %Z}" if value else "-"

        issue = bugs.ISSUE_URL.format(number=bug.github_issue) if bug.github_issue else "chưa gắn"
        write(f"== Hồ sơ bug {bug.code}: {bug.title} ==")
        write(f"  Đang phụ trách:      {bug.owner}")
        write(f"  Trạng thái:          {bug.status}" + (f" (đã mở lại {bug.reopened_count} lần)" if bug.reopened_count else ""))
        if bug.merged_into_id:
            write(f"  Đã gộp vào:          {bug.merged_into.code}")
        write(f"  GitHub Issue chính:  {issue}")
        write(f"  Phát hiện từ:        {when(bug.first_seen_at)} | gần nhất {when(bug.last_seen_at)}")
        write(f"  Chức năng ảnh hưởng: {bug.affected_feature}")
        write(f"  Phiên bản ảnh hưởng: {', '.join(bug.affected_versions) or '-'}")
        write(f"  Số lần xảy ra:       {bug.occurrence_count} trên {bug.affected_node_count} Node")
        write(f"  Nguyên nhân:         {bug.root_cause or 'đang xác minh'}")
        write(f"  Sửa tại (PR/commit): {bug.fix_ref or '-'}")
        write(f"  Test chứng minh:     {bug.test_ref or '-'}")
        write(f"  Phiên bản đã triển khai và xác nhận: {bug.deployed_version or '-'}")
        write("  Sự cố liên quan:")
        for incident in bug.incidents.all().order_by("occurred_at"):
            where = f"Node {incident.origin_node_id}" if incident.origin_node_id else incident.origin_profile
            write(f"    {incident.code}  {when(incident.occurred_at)}  {where}  phiên bản {incident.software_version}")
        write("  Lịch sử xử lý:")
        for entry in bug.history.all():
            write(f"    {when(entry.at)}  {entry.actor}: {entry.event} {entry.detail}".rstrip())

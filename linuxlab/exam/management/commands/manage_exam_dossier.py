"""Reading a session dossier, on any LinuxLab install (Phase 2 backlog
E13; ADR-017 point 9; requirement R43). Neither action reads or writes a
database: the dossier file is all they need.

    manage.py manage_exam_dossier verify <FILE> [--public-key-file <PEM>]
        Check the dossier: every file against the manifest, the Node's
        signature, the event log, every variant, every sealed submission,
        every grading by grading the sealed answers again, and the stated
        conditions against the ones the log recorded. With
        `--public-key-file` -- the PUBLIC half of the Node's dossier
        signing key -- it also checks that this Node signed it. Without,
        it prints the fingerprint of the key that signed, to be compared
        by hand with the one registered for the Node.

    manage.py manage_exam_dossier show <FILE> --candidate <NUMBER>
        Rebuild one candidate from the dossier: the paper as it was
        shown, the answers given, each grading with its score computed
        again, and the events about the candidate. Refused when the
        dossier does not verify.

Both fail with a non-zero exit when anything is wrong.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from linuxlab.exam.dossier_reader import (
    DossierError,
    read_dossier,
    rebuild_candidate,
    verify_dossier,
)
from linuxlab.sync.dossier_keys import NodeSigningKeyError, signing_public_key_from_pem


def _read(path_text):
    path = Path(path_text)
    try:
        return path.read_bytes()
    except OSError as exc:
        raise CommandError(f"cannot read {path}: {exc.strerror}") from None


def _answer_lines(question):
    """The answer to one question of a rebuilt paper, in the shape of its
    type. What the candidate typed is quoted: it is their text, not ours."""
    answer = question["answer"] or {}
    lines = []
    if question["type"] == "true_false_four":
        marks = {True: "true", False: "false", None: "-"}
        values = answer.get("selected_values", {})
        for statement in question["choices"]:
            lines.append(f"[{marks[values.get(statement['id'])]}] {statement['text']}")
    else:
        selected = answer.get("selected_option_ids", [answer.get("selected_option_id")])
        for choice in question["choices"]:
            lines.append(f"{'[x]' if choice['id'] in selected else '[ ]'} {choice['text']}")
    for name in ("selected_value", "answer_text", "answer_number"):
        if name in answer:
            lines.append(f"answer: {json.dumps(answer[name], ensure_ascii=False)}")
    if question["answer"] is None:
        lines.append("not answered")
    return lines


class Command(BaseCommand):
    help = "Session dossier reader: verify, show. Needs no database."

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)
        verify = subparsers.add_parser("verify")
        show = subparsers.add_parser("show")
        show.add_argument("--candidate", required=True, help="The candidate number.")
        for sub_parser in (verify, show):
            sub_parser.add_argument("file", help="The dossier file.")
            sub_parser.add_argument(
                "--public-key-file",
                help="The Node's dossier signing PUBLIC key, in PEM.",
            )

    def handle(self, *args, **options):
        del args
        try:
            dossier = read_dossier(_read(options["file"]))
        except DossierError as exc:
            raise CommandError(str(exc)) from None
        trusted = None
        if options["public_key_file"]:
            try:
                trusted = signing_public_key_from_pem(_read(options["public_key_file"]))
            except NodeSigningKeyError as exc:
                raise CommandError(str(exc)) from None
        verification = verify_dossier(dossier, trusted_public_key=trusted)
        if options["action"] == "verify":
            self._verify(dossier, verification)
        else:
            self._show(dossier, verification, options["candidate"])

    def _signature_line(self, verification):
        if not verification.signature_valid:
            return "signature: NOT valid"
        if verification.trusted is None:
            return "signature: valid, by a key NOT checked"
        if verification.trusted:
            return "signature: valid, by the key given"
        return "signature: valid, but NOT by the key given"

    def _verify(self, dossier, verification):
        manifest = dossier.manifest
        try:
            session, counts = manifest["session"], manifest["counts"]
            self.stdout.write(f"session: {session['public_id']} ({session['name']})")
            self.stdout.write(f"node: {manifest['node_id']}")
            self.stdout.write(f"exported at: {manifest['exported_at']}")
            self.stdout.write(
                f"candidates: {counts['candidates']}, submissions: {counts['submissions']}, "
                f"gradings: {counts['gradings']}, events: {counts['events']}"
            )
            conditions = manifest["conditions"]
            self.stdout.write(
                f"conditions: purpose {conditions['purpose']}, "
                f"protection level {conditions['protection_level']}"
            )
        except (LookupError, TypeError):
            self.stdout.write("the manifest does not describe its session as the format says")
        self.stdout.write(f"signed by: {verification.key_fingerprint}")
        self.stdout.write(self._signature_line(verification))
        if verification.trusted is None:
            self.stdout.write(
                self.style.WARNING(
                    "No key was given: compare the fingerprint above with the one registered "
                    "for the Node before relying on this dossier."
                )
            )
        for note in verification.notes:
            self.stdout.write(f"NOTE: {note}")
        for problem in verification.problems:
            self.stdout.write(f"PROBLEM: {problem}")
        if verification.problems:
            count = len(verification.problems)
            raise CommandError(
                f"the dossier does not verify: {count} problem{'s' if count != 1 else ''}"
            )
        self.stdout.write(self.style.SUCCESS("OK: nothing wrong was found"))

    def _show(self, dossier, verification, candidate_number):
        if verification.problems:
            raise CommandError(
                "the dossier does not verify; run `verify` to see what is wrong with it"
            )
        try:
            rebuilt = rebuild_candidate(dossier, candidate_number)
        except LookupError as exc:
            raise CommandError(str(exc.args[0])) from None
        write = self.stdout.write
        candidate = rebuilt["candidate"]
        write(self._signature_line(verification) + f" ({verification.key_fingerprint})")
        write(
            f"candidate: {candidate['candidate_number']} {candidate['display_name']} "
            f"({candidate['group_label']})"
        )
        if rebuilt["submission"] is None:
            write(
                "no attempt and no submission"
                if rebuilt["attempt"] is None
                else "an attempt and no submission"
            )
        else:
            submission = rebuilt["submission"]
            write(f"sealed: {submission['sealed_how']} at {submission['sealed_at']}")
            write(f"content hash: {submission['content_hash']}")
            for grading in rebuilt["gradings"]:
                line = (
                    f"score: {grading['recomputed_score']} / {grading['max_score']} "
                    f"(grading {grading['number']}, {grading['kind']})"
                )
                if grading["reason"]:
                    line += f" -- {grading['reason']}"
                if not grading["in_force"]:
                    line += " [replaced]"
                write(line)
        for section in rebuilt["paper"]:
            for question in section["questions"]:
                write("")
                write(f"{question['number']}. {question['prompt']} ({question['points']} points)")
                for line in _answer_lines(question):
                    write(f"   {line}")
                if question["answer"] is not None and question["correct"] is not None:
                    if question["correct"]:
                        verdict = "right"
                    else:
                        verdict = "wrong" if question["earned"] == "0" else "partly right"
                    write(f"   {verdict}, {question['earned']} points")
        if rebuilt["history"]:
            write("")
            write("events:")
            for event in rebuilt["history"]:
                line = (
                    f"  {event['sequence']:>4} {event['occurred_at']} {event['action']} "
                    f"by {event['actor_kind']}"
                )
                if event["workstation"]:
                    line += f" at {event['workstation']}"
                if event["reason"]:
                    line += f" -- {event['reason']}"
                write(line)

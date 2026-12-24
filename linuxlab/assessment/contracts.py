from typing import Any, Protocol


class QuestionProvider(Protocol):
    """Stable extension boundary for question types (ADR-013).

    learner_payload() receives only learner-visible content, never the
    answer_key or scoring, so a safe serializer cannot accidentally leak
    grading data. content/answer_key/scoring always come from the SAME
    immutable QuestionVersion (Task 06 correction).
    """

    type_key: str

    def validate(
        self, content: dict[str, Any], answer_key: dict[str, Any], scoring: dict[str, Any]
    ) -> None: ...

    def learner_payload(self, content: dict[str, Any]) -> dict[str, Any]: ...

    def choice_ids(self, content: dict[str, Any]) -> list[str]:
        """The ids of the parts of the question a response names -- the
        options picked from, the statements judged -- in authored order;
        empty for a type without such parts. An exam may show them in
        another order (Phase 2 backlog E6); the ids are what a response
        names, so the order shown never changes grading."""
        ...

    def validate_response(self, content: dict[str, Any], response: Any) -> None:
        """Raise ValueError unless `response` is a well-formed response to
        this content -- the shape evaluate() expects, naming only what the
        content offers. It never looks at the answer key: a wrong answer is
        well formed. An exam checks each save with it (Phase 2 backlog E8)."""
        ...

    def evaluate(
        self,
        content: dict[str, Any],
        answer_key: dict[str, Any],
        scoring: dict[str, Any],
        response: Any,
    ) -> dict[str, Any]: ...

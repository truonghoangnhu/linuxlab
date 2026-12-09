"""Blueprints ("ma trận đề") and the seeded draw from the question bank
(Phase 2 backlog E2; ADR-017 section 2; requirements R03 and R04).

Public service functions of linuxlab.assessment. The draw returns plain,
JSON-safe data -- exact question version references and points, never
question content or an answer key -- so that linuxlab.exam can freeze it
into an ExamVersion without touching an assessment model.
"""

import hashlib
import re
import secrets
from decimal import Decimal

from django.db import models

from linuxlab.assessment.models import Blueprint
from linuxlab.assessment.services import QUESTION_LEVELS, find_question_versions

# How a paper is drawn; recorded with every draw so a later algorithm can
# be told apart from this one.
#
# For each cell, in blueprint order: the candidates are the latest
# published versions of the bank's questions with the blueprint's subject
# and grade and the cell's topic and level. Each candidate is ranked by
#   SHA-256(seed + "\n" + topic + "\n" + level + "\n" + question public_id)
# (UTF-8, hexadecimal), and the cell takes its `count` lowest ranks, in
# rank order. The result depends only on the seed and on which questions
# are in the bank -- not on row order, the Python version or the machine --
# and anyone can recompute it by hand.
DRAW_ALGORITHM = "sha256-rank-v1"

_CELL_KEYS = {"topic", "level", "count", "points_each"}
_NAME_LIMIT = 255
_SUBJECT_LIMIT = 100
_GRADE_LIMIT = 20
_TOPIC_LIMIT = 200
_SEED_LIMIT = 64
# Points of one question: up to 3 digits and 2 decimals, e.g. "0.25", "1".
_POINTS = re.compile(r"\d{1,3}(\.\d{1,2})?")
_SEED = re.compile(r"[\x21-\x7e]+")


class BlueprintNotFeasible(ValueError):
    """The bank cannot fill the blueprint. `shortages` lists every cell
    that is short, as blueprint_shortages() returns them."""

    def __init__(self, shortages):
        self.shortages = shortages
        reasons = "; ".join(
            f"{s['topic']} / {s['level']}: needs {s['required']}, bank has {s['available']}"
            for s in shortages
        )
        super().__init__(f"the question bank cannot fill the blueprint: {reasons}")


def _clean_text(value, label, limit):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")  # noqa: TRY004
    value = value.strip()
    if not value:
        raise ValueError(f"{label} must not be empty")
    if len(value) > limit:
        raise ValueError(f"{label} is longer than {limit} characters")
    return value


def _clean_cell(cell):
    if not isinstance(cell, dict):
        raise ValueError("each blueprint cell must be an object")  # noqa: TRY004
    extra = set(cell) - _CELL_KEYS
    if extra:
        raise ValueError(f"blueprint cell contains unexpected fields: {sorted(extra)}")
    missing = _CELL_KEYS - set(cell)
    if missing:
        raise ValueError(f"blueprint cell is missing fields: {sorted(missing)}")

    topic = _clean_text(cell["topic"], "cell topic", _TOPIC_LIMIT)
    level = cell["level"]
    if level not in QUESTION_LEVELS:
        raise ValueError(f"cell level must be one of {list(QUESTION_LEVELS)}")
    count = cell["count"]
    if type(count) is not int or count < 1:
        raise ValueError("cell count must be a positive whole number")
    points_each = cell["points_each"]
    if isinstance(points_each, str):
        points_each = points_each.strip()
    if (
        not isinstance(points_each, str)
        or not _POINTS.fullmatch(points_each)
        or Decimal(points_each) <= 0
    ):
        raise ValueError(
            "cell points_each must be a positive decimal as text, with at most "
            'two decimals, for example "0.25"'
        )
    return {"topic": topic, "level": level, "count": count, "points_each": points_each}


def _clean_cells(cells):
    if not isinstance(cells, list):
        raise ValueError("blueprint cells must be a list")  # noqa: TRY004
    if not cells:
        raise ValueError("a blueprint needs at least one cell")
    cleaned = [_clean_cell(cell) for cell in cells]
    seen = set()
    for cell in cleaned:
        key = (cell["topic"], cell["level"])
        if key in seen:
            raise ValueError(f"more than one cell for topic and level {key}")
        seen.add(key)
    return cleaned


def create_blueprint(*, name, subject, grade, cells):
    """A new, immutable Blueprint. `cells` is a list of
    {"topic", "level", "count", "points_each"}; each topic and level pair
    appears once. Whether the bank can fill it is a separate question that
    changes as the bank grows: see blueprint_shortages()."""
    blueprint = Blueprint(
        name=_clean_text(name, "blueprint name", _NAME_LIMIT),
        subject=_clean_text(subject, "blueprint subject", _SUBJECT_LIMIT),
        grade=_clean_text(grade, "blueprint grade", _GRADE_LIMIT),
        cells=_clean_cells(cells),
    )
    # Blueprint.save() rejects every ordinary write; this is the one
    # controlled insertion, after validation (the PublicationSnapshot
    # pattern).
    models.Model.save_base(blueprint, force_insert=True)
    return blueprint


def get_blueprint(public_id):
    return Blueprint.objects.get(public_id=public_id)


def _candidates(blueprint, cell):
    return find_question_versions(
        subject=blueprint.subject, grade=blueprint.grade, topic=cell["topic"], level=cell["level"]
    )


def _shortages(blueprint, candidates_per_cell):
    return [
        {
            "topic": cell["topic"],
            "level": cell["level"],
            "required": cell["count"],
            "available": len(candidates),
        }
        for cell, candidates in zip(blueprint.cells, candidates_per_cell, strict=True)
        if len(candidates) < cell["count"]
    ]


def blueprint_shortages(blueprint_public_id):
    """The cells the bank cannot fill right now, in blueprint order, each
    as {"topic", "level", "required", "available"}. An empty list means
    the blueprint is feasible."""
    blueprint = get_blueprint(blueprint_public_id)
    return _shortages(blueprint, [_candidates(blueprint, cell) for cell in blueprint.cells])


def _clean_seed(seed):
    if seed is None:
        return secrets.token_hex(16)
    if not isinstance(seed, str) or not _SEED.fullmatch(seed) or len(seed) > _SEED_LIMIT:
        raise ValueError(
            f"seed must be 1 to {_SEED_LIMIT} printable ASCII characters without spaces"
        )
    return seed


def _rank(seed, cell, question_public_id):
    text = "\n".join([seed, cell["topic"], cell["level"], str(question_public_id)])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def draw_from_blueprint(blueprint_public_id, *, seed=None):
    """Draw one paper that satisfies the blueprint (see DRAW_ALGORITHM).

    Returns {"blueprint_public_id", "seed", "algorithm", "items"}; each
    item is {"question_public_id", "question_version", "topic", "level",
    "points"}, in the order of the blueprint's cells. With no `seed`, a
    random one is generated; the returned seed reproduces the paper as
    long as the bank holds the same questions for the blueprint's cells.

    Raises BlueprintNotFeasible, naming every short cell, when the bank
    cannot fill the blueprint.
    """
    seed = _clean_seed(seed)
    blueprint = get_blueprint(blueprint_public_id)
    candidates_per_cell = [_candidates(blueprint, cell) for cell in blueprint.cells]
    shortages = _shortages(blueprint, candidates_per_cell)
    if shortages:
        raise BlueprintNotFeasible(shortages)

    items = []
    for cell, candidates in zip(blueprint.cells, candidates_per_cell, strict=True):
        ranked = sorted(
            candidates, key=lambda version: _rank(seed, cell, version.question.public_id)
        )
        items.extend(
            {
                "question_public_id": str(version.question.public_id),
                "question_version": version.version,
                "topic": cell["topic"],
                "level": cell["level"],
                "points": cell["points_each"],
            }
            for version in ranked[: cell["count"]]
        )
    return {
        "blueprint_public_id": str(blueprint.public_id),
        "seed": seed,
        "algorithm": DRAW_ALGORITHM,
        "items": items,
    }

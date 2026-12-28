"""The labelled questions in eval/questions.jsonl."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Kind = Literal["document", "order", "unanswerable"]
LanguageCode = Literal["en", "hi", "hinglish"]
LANGUAGES: tuple[LanguageCode, ...] = ("en", "hi", "hinglish")
LANGUAGE_NAMES = {"en": "English", "hi": "Hindi", "hinglish": "Hinglish"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExpectedSource(_Strict):
    """A passage that answers the question: its document, section and a verbatim phrase."""

    document: str
    section: str
    evidence: str = Field(min_length=3)


class AnswerPoint(_Strict):
    """Something a correct answer must say; any one of ``any_of`` counts."""

    point: str
    any_of: list[str] = Field(min_length=1)


class Question(_Strict):
    id: str = Field(pattern=r"^[a-z]{2}-\d{2}$")
    language: LanguageCode
    kind: Kind
    question: str = Field(min_length=1, max_length=2000)
    # Document questions: passages that answer it (any one is enough).
    sources: list[ExpectedSource] = []
    # Order questions: tools whose successful call answers it (any one is enough).
    tools: list[str] = []
    answer_points: list[AnswerPoint] = []
    # Phrases a correct answer must not contain (guessed delivery dates and the like).
    must_not: list[str] = []

    @model_validator(mode="after")
    def labels_match_kind(self) -> "Question":
        if self.kind == "document" and not (self.sources and self.answer_points):
            raise ValueError(f"{self.id}: document questions need sources and answer_points")
        if self.kind == "order" and not (self.tools and self.answer_points):
            raise ValueError(f"{self.id}: order questions need tools and answer_points")
        if self.kind == "unanswerable" and (self.sources or self.tools or self.answer_points):
            raise ValueError(f"{self.id}: unanswerable questions have no sources or answers")
        if self.kind != "document" and self.sources:
            raise ValueError(f"{self.id}: only document questions have sources")
        return self


def load_questions(path: Path) -> list[Question]:
    questions = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            questions.append(Question.model_validate(json.loads(line)))
        except ValueError as exc:
            raise ValueError(f"{path.name} line {number}: {exc}") from exc
    ids = [q.id for q in questions]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"{path.name}: duplicate ids {duplicates}")
    return questions


def dataset_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]

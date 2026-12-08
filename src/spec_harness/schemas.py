"""Pydantic models that act as output contracts for the LLM calls."""

import re
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from spec_harness.persist import AdrWrite, ExistingAdrLink, NewAdr


class ExistingAdrSummary(BaseModel):
    """An ADR that already exists and relates to the target spec."""

    adr_id: str = Field(description="Existing ADR id such as 'ADR-0003'.")
    title: str
    path: str = Field(description="ADR file path relative to the repository root.")
    summary: str = Field(description="One or two sentences on the decision it records.")
    status: str = "accepted"


class ScoutReport(BaseModel):
    """Result of the repository inspection performed by the Scout."""

    target_spec_path: str = Field(description="Path given in the request, copied verbatim.")
    document_language: Literal["ja", "en"] = Field(
        description="'ja' for Japanese; 'en' for English and every other language."
    )
    existing_spec_content: str = Field(
        default="", description="Full current markdown of the target spec, '' if absent."
    )
    existing_related_adrs: list[ExistingAdrSummary] = Field(
        default_factory=list,
        description="ADRs whose related_specs point at the target or whose topic overlaps.",
    )
    code_facts: list[str] = Field(
        default_factory=list,
        description="Verifiable facts with file references that the Writer needs.",
    )
    inspected_files: list[str] = Field(
        default_factory=list, description="Files actually opened, relative to the root."
    )


class AdrDraft(BaseModel):
    """LLM-facing ADR entry. Either a new ADR (``existing_adr_path`` is null) or a link to
    an existing one, in which case only ``title``, ``existing_adr_path`` and
    ``related_specs`` are needed. :meth:`to_adr_write` turns it into the domain type."""

    title: str
    existing_adr_path: str | None = Field(
        default=None,
        description=(
            "Path of an existing ADR this entry links to (relative to the repository root, "
            "exactly as listed in the request). The harness only adds missing related_specs "
            "to that file and never rewrites its body. None for a new ADR."
        ),
    )
    slug: str = Field(default="", description="New ADR only: lowercase ASCII, hyphenated.")
    context: str = Field(default="", description="New ADR only: forces behind the decision.")
    decision: str = Field(default="", description="New ADR only: the decision itself.")
    consequences: str = Field(default="", description="New ADR only.")
    rejected_alternatives: list[str] = Field(default_factory=list)
    related_specs: list[str] = Field(
        default_factory=list, description="Spec paths this ADR refers to."
    )

    def to_adr_write(self) -> AdrWrite:
        """Convert to the persistence sum type; raises :class:`ValueError` when inconsistent."""
        for path in (*self.related_specs, self.existing_adr_path):
            if path is not None and re.search(r"[\x00-\x1f\x7f]", path):
                raise ValueError(f"ADR {self.title!r}: {path!r} is not a single-line path")
        related = tuple(self.related_specs)
        if self.existing_adr_path is not None:
            return ExistingAdrLink(path=self.existing_adr_path, related_specs=related)
        if not self.decision.strip():
            raise ValueError(
                f"ADR {self.title!r} has neither existing_adr_path nor a decision: link an "
                "existing ADR or describe the new one"
            )
        return NewAdr(
            title=self.title,
            slug=self.slug or self.title,
            context=self.context,
            decision=self.decision,
            consequences=self.consequences,
            rejected_alternatives=tuple(self.rejected_alternatives),
            related_specs=related,
        )


class SpecEditEntry(BaseModel):
    """One human-reviewable edit made while cleaning or rewriting the spec.

    Edit logs never reach the spec file or any ADR file; they are reported to the caller
    and saved under ``--debug-dir`` only.
    """

    action: Literal[
        "dropped_noise",
        "moved_to_adr",
        "strengthened_invariant",
        "rewrote_present_tense",
    ]
    before_excerpt: str = Field(
        description="Verbatim excerpt from the existing spec or from the input material."
    )
    after_target: str = Field(
        description=(
            "The rewritten wording, the ADR slug it moved to, or 'discarded' when removed."
        )
    )
    reason: str


class SpecBundle(BaseModel):
    """Writer output: the complete spec file plus the ADRs it spun off."""

    target_spec_path: str = Field(description="Path given in the request, copied verbatim.")
    spec_markdown: str = Field(description="The complete new spec file (Clean Rewrite).")
    adrs: list[AdrDraft] = Field(
        default_factory=list,
        description="Only decisions that cannot be stated as present-tense facts.",
    )
    discarded_noise: list[str] = Field(
        default_factory=list,
        description="Dates, history, phase plans and ADR references removed from the spec.",
    )
    edit_log: list[SpecEditEntry] = Field(
        default_factory=list,
        description=(
            "Every removal, ADR move, invariant strengthening and present-tense rewrite. "
            "Never written to the spec or ADR files."
        ),
    )

    @model_validator(mode="after")
    def _link_adrs_to_target(self) -> Self:
        for adr in self.adrs:
            if self.target_spec_path not in adr.related_specs:
                adr.related_specs.append(self.target_spec_path)
        return self


ReviewCategory = Literal[
    "IMPLICIT_WHY",
    "IMPLICIT_TEMPORAL",
    "SHADOWED_ALTERNATIVE",
    "META_REFERENCE",
    "ADR_SEPARATION",
    "WEAKENED_INVARIANT",
    "SPEC_LOSS",
]
ReviewSeverity = Literal["Blocking", "Warning", "Info"]


class ReviewFinding(BaseModel):
    """One reviewer finding."""

    category: ReviewCategory
    severity: ReviewSeverity
    quote: str = Field(description="Exact offending snippet from the spec or ADR.")
    reason: str
    suggested_fix: str = Field(description="Replacement wording in the document's language.")


class ReviewResult(BaseModel):
    """Reviewer output. The verdict is FAIL exactly when a Blocking finding exists."""

    verdict: Literal["PASS", "FAIL"]
    findings: list[ReviewFinding] = Field(default_factory=list)
    summary: str = ""

    @model_validator(mode="after")
    def _derive_verdict(self) -> Self:
        blocking = any(finding.severity == "Blocking" for finding in self.findings)
        self.verdict = "FAIL" if blocking else "PASS"
        return self

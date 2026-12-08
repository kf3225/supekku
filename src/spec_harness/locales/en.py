"""English writer / reviewer addendum injected into the English prompt skeletons."""

WRITER_ADDENDUM = """\
## English style rules
- Simple present tense only: "The service uses ...", "The endpoint returns ...", "MUST", "MUST NOT".
- State runtime cause and effect as present-tense If-Then:
  "On token expiration, the API returns `401 Unauthorized`."
- No future or provisional wording: "will support", "going forward", "for now",
  "temporarily", "planned", "Phase 2".
- No past or comparison wording: "migrated from", "previously", "instead of X",
  "replaced the old".
- No rationale. Turn reasons into invariants or prohibitions.
  Bad:  "We lock tables in this order to avoid deadlocks."
  Good: "Lock order MUST be `accounts` then `ledger`. Concurrent execution is prohibited."
- Out of scope is a present-tense fact: "CSV export is out of scope."

### Few-shot (Bad -> Good)
Bad:  We decided to use JWT for authentication.
Good: Authentication uses JWT.
Bad:  The API previously used session cookies and was migrated to JWT.
Good: (delete; put the reason in an ADR if it matters)
Bad:  Token refresh is not implemented yet and will be added in Phase 2.
Good: On token expiration, the API returns `401 Unauthorized`. ("Phase 2" is discarded noise)
Bad:  See ADR-0003 for the rationale behind the lock order.
Good: (delete; references go ADR -> spec only)
Bad:  Concurrent execution is discouraged because it causes deadlocks.
Good: Concurrent execution is prohibited.
"""

REVIEWER_ADDENDUM = """\
## English-specific checks
- Hidden Why: "because", "in order to", "so that", "to avoid", "the reason for" is
  IMPLICIT_WHY when it justifies a design choice rather than a runtime cause.
- Hidden timeline: "currently", "at this point", "for now", "temporarily", "will", "yet",
  "going forward", "Phase N", "initially" is IMPLICIT_TEMPORAL.
- Shadowed alternative: "instead of X", "rather than X", "unlike the old", "no longer",
  "migrated from" is SHADOWED_ALTERNATIVE.
- Weakened invariant: "should", "is recommended", "is discouraged", "we prefer",
  "when possible" is WEAKENED_INVARIANT; propose "MUST" or "is prohibited".
- False-Positive Guard (do not flag): present-tense If-Then ("On token expiration,
  returns 401"), "is out of scope", "is not supported", "MUST" / "MUST NOT" statements,
  frontmatter and code blocks.
- SPEC_LOSS: compare with the existing spec content. Dropping dates, history, ADR
  references or "planned" notes is fine. A timeout value, error code, constraint or API
  definition that disappeared or was weakened without the instruction asking for it is
  Blocking. Removals the instruction explicitly requests are intentional, not a loss.
"""

# Lab extraction is not clinical approval

The existing OCR system is an assistive document reader, not a trusted lab
measurement source. An extracted row (including a proposed date and unit) can
be wrong. Migration 018 is additive: all prior reports have null review marker,
so legacy automatic values and timeline records are hidden from clinical QA and
history until a human explicitly reviews the original. There was no prior
reliable human-review provenance for lab values. Do not backfill approval merely
from a completed extraction or a machine-generated source label. Unreviewed
legacy projections remain intact in the database until review; a missing original
hash prevents confirmation. Existing old QA conversation history may contain
pre-gate suggestions and requires additional migration/handling before deployment.

A current worker lease saves only bounded `lab_drafts`, never patient-facing
verified projections. The scoped document detail response separates candidates
from approved values. A document writer must expressly confirm comparison with
the original, submit its exact digest and a decision for every current candidate.
The endpoint rechecks permission after locking the report. Approvals contain the
explicit corrected tuple; rejections produce no measurement. Reviewed rows with
no confirmed date do not produce history events. No clinical recommendation is
generated for reviewed rows, and a review approves a subset rather than proves
coverage of the entire report. Missing measurements must wait for a later manual
entry or reviewed revision feature rather than be invented.

Successful review is immutable for this milestone. Review records retain original
candidate tuples, original digest, reviewer, timestamp and decisions (plus old
legacy projections if any). Clinical rows and history are replaced atomically in
one transaction. Duplicate or stale confirmations fail; review requires the
current patient and documents write scope. Existing patient/adult/guardian rules
apply. This is not clinician validation or a medical recommendation.

Upgrade before starting any new code. Never run old and new readers side by side:
old readers do not enforce review. Downgrade is refused when drafts, review or
lab projections exist; a rollback with data requires explicit reviewed backup and
migration, not a silent return to automatically trusted OCR. The new product must
not be deployed with dirty hosted AI code or real patient information. Mock tests
and generated migration SQL do not establish actual PostgreSQL row-lock behavior,
role permissions or joint frontend/clinical safety; validate on a disposable
fictional database before any deployment.

The obsolete product demo seed returns 410 without writing synthetic records; old demo rows remain physically preserved but never enter clinical readers. Unknown per-row dates are never inherited from top-level report dates. A known source digest is a stored identity plus explicit reviewer attestation, not a new storage re-verification during this mutation. Document authorization is rechecked after report locking, but revocation after that check is not proven linearizable; test transaction races on a disposable database.

All clinical readers apply the same structural/semantic receipt validator after
a bounded, joined database prefilter. Receipt decisions must cover exactly the
current unique draft IDs, and every approved tuple must validate; a damaged
receipt cannot leak its clinical projections. Validation is cached per report
within the fetched slice. QA returns at most 50 rows and per-test history at most
200; invalid rows can underfill these limits. The timeline overview counts only
validated observations in its deterministic newest 1,000-row sample and includes
bounded_sample, sample_limit and sample_may_be_truncated fields, not an archive
total. No global archive enumeration or per-row database queries are required.

Readers also compare projected measurement tuples to the validated, approved
receipt multiset: report values include panel and printed range text, timeline
events compare their narrower stored column set (known date only). Unexpected
legacy explanations, canonical metadata, flags, provenance, corrected values,
extra duplicates or all-reject projections are not exposed. This bounds
membership of returned rows, not cryptographic authentication of database
writes or proof that all reviewed observations are still present; an identical
forged tuple cannot be distinguished from the corresponding approved tuple.
Missing rows and total-count reconciliation remain separate release gates.

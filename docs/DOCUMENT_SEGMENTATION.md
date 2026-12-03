# Document segmentation

The upload route validates each original, stores it under a generated key and stages an identification job in the same database transaction. Duplicate SHA-256 values are scoped to the current workspace. A reprocess flag selects the existing immutable original for a new identification job.

Workers use a strict structured response and check that the model accounted for each page exactly once. Batches contain up to eight page images. Edges of neighboring batches are flagged for grouping review. An invalid or incomplete page assignment creates a group covering the whole batch with a review flag. The single-document override uses the ordered upload and page sequence without a model call.

Grouping review shows source thumbnails and supports reordering, splitting, merging, renaming and editing document type across uploads. Replaced groups must account for their original pages. A grouping change increments its source revision, while older translations retain their own page snapshots. Auto-translation applies to confirmed groups when enabled.

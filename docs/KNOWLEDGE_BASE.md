# Person knowledge base and layout templates

## Knowledge base

Every workspace has the same sections for identity, residence and contact, family, education, employment and finances, property, and other records. Four common identity fields use canonical keys. Other facts keep a document-specific label, so a property record can add parcel facts without changing the schema for someone who has only a citizenship certificate.

Web translations extract profile facts from the original pages during the draft request. Proposed facts appear directly in **Knowledge base**, with their values, review statuses and links to original pages. Additional instructions and output contribute to the draft's token usage. If the draft facts are missing or invalid, the worker saves the DOCX and automatically queues a separate extraction request for the same frozen source pages. That fallback can incur API charges. A revision with a successful extraction reuses its evidence. Earlier facts and their provenance stay available after regrouping. To populate older documents without facts through the web app, translate them again.

Reviewers can correct and confirm values or dismiss suggestions. The original extracted value remains available for comparison. The API's confirmed summary consolidates equivalent values and counts their distinct source pages. Competing readings for common identity fields are flagged. Confirmed, undisputed values from independent source pages belonging to the same person can be used as cross-checks. When verification is requested and those comparisons flag a discrepancy, the existing full verification pass rereads the relevant fields. A clear reading in the current source takes priority. The profile value cannot substitute for a blank or unreadable field. Every workspace's facts and source documents follow the existing owner or admin access rules. `PROFILE_MODEL` selects the model used for fallback or standalone extraction. Inline extraction uses the translation model.

Profile facts display complete, supported B.S. dates as A.D. only. Birth dates confirmed in either calendar match by their Gregorian day. The source value is preserved internally for evidence and verification.

## Corrections from reviewed Word files

When adding a corrected DOCX, select the translation version it was edited from. **Review corrections** compares explicitly labeled names, birth dates, citizenship numbers and national ID numbers in both versions. It suggests a change only when it can match the earlier reading to one profile fact from the same frozen source pages. Ambiguous, highlighted and unmatched fields can still be reviewed directly in the knowledge base.

Confirm each change against its linked source page. Confirmation preserves the extracted reading, records the corrected version as provenance, and uses the same per-person verification rules as other confirmed facts. This comparison and confirmation run locally with no AI requests. Uploading a file or approving its overall translation review does not confirm individual facts.

## Reusable translation layouts

1. Confirm the document grouping and translate it normally. The worker compares the source form's ruled geometry with layouts for the same document type and owner. This works with digital PDFs and sufficiently clear ruled scans.
2. A unique approved match is applied automatically. A clearly different ruled form gets a new layout version when its editable DOCX has a table. The new version appears as **saved for review**.
3. Approve the translation through the usual **Human review** form to make its new layout available for future matching. Libraries are shared across workspaces with the same owner.

A template stores normalized source rulings, page geometry, section breaks, paragraph roles, and editable table topology including columns and merged cells. It contains no document values, excerpts or page images. Format identification runs locally without additional AI requests. Unclassified documents, unclear rulings, and close or competing matches take the general translation path.

Translation uses the recognized layout as guidance. The worker applies the saved geometry and alignment locally when the result has the same topology. If the result differs, the DOCX stays available and its review screen shows **Template layout needs review**. After upgrading, `python -m scripts.index_approved_layouts` can index older approved translations from their frozen source pages, using the same matching rules without an AI request.

## Deployment

Apply Alembic through revision `cb4c02ec92bb` before restarting the API, dispatcher, and workers. The correction migration adds optional links to the base translation and the version used to confirm each fact. Older corrected uploads have no recorded base version. Rolling back the correction migration removes these links while retaining DOCX versions and confirmed values. Rolling back with saved layout candidates, or rolling back the original profile schema with standalone profile jobs, requires restoring an earlier database backup.

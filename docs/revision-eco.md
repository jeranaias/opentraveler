# Revisions, ECOs and re-release

This page describes what the system does today, then what a shop's ECO process needs on top of it, and which parts of that are still open.

## As built

### In OpenTraveler

| Event | What happens |
|---|---|
| Upload a STEP file | A new draft: `drafted`. The audit trail records who uploaded it and the part data. |
| Edit a line | The draft goes to `in_review`. The audit records the field, old value, new value, who and when. The line becomes `ready` with "engineer confirmed". |
| Edit an **approved** draft | The approval is revoked (audit: `approval_revoked`) and the draft goes back to `in_review`. |
| Approve | Signed with the user, a timestamp and a SHA-256 of the draft content. Refused while any line is flagged, unless it is explicitly accepted. |
| Release | Only an approved draft whose content still matches the signed hash. |
| Edit a **released** draft | The released draft is frozen. A new revision `<id>-r2` is created and the old one points to it (`lineage.superseded_by`). Editing the superseded draft is refused. |
| Answer a question (material, lot size, finish, revision) | Routing, inspection and drawing are re-drafted from the stored geometry. Earlier line edits are replaced (but kept in the audit trail). |

Note that a new OpenTraveler revision (`-r2`) is a revision of the *draft*. The part revision (`PartInput.revision`, "A", "B") only changes when someone answers the `revision` question or uploads the new STEP file with the new revision letter.

### In Carbon

| Case | What happens |
|---|---|
| First release of part P rev A | An item is created (readable id P, revision A), with a Draft make method, operations and a Draft inspection plan. Both are activated, then read back and compared. |
| Re-release of P rev A, unchanged | Detected by the read-back (`check_current`). Nothing is written. |
| Re-release of P rev A, changed | A new Draft make-method version is written, then activated. The previous Active version is **archived, not edited**. The inspection plan gets a new version the same way. |
| Release of P rev B | A separate item row for revision B. Rev A and its Active method are untouched. |

So history is never rewritten in Carbon: every released state is an archived version you can go back to.

## A practical ECO flow on top of this

1. **Trigger.** A customer sends rev B, or the floor raises a change, for example "the R6 corner needs a 12 mm cutter".
2. **New draft.**
   - Rev letter change: upload the rev B STEP file with `revision=B`. You get a new draft and a new Carbon item.
   - Process-only change at the same rev: edit the released rev A draft. You get `<id>-r2`, approval is required again, and the release writes a new method version under the same item.
3. **Review.** Compare the new draft with the old one: ops, times, characteristics. Today you compare `GET /drafts/<old>` with `GET /drafts/<new>`; a diff endpoint is a gap (below).
4. **Approve** with the reason in the approval note, and **release**.
5. **Open jobs.**
   - Carbon jobs created from rev A keep the method they were created from.
   - Decide per job whether to finish it on rev A or re-issue it. This is a Carbon-side decision; OpenTraveler does not touch jobs.
6. **FAI.**
   - A rev change of the design (form, fit, function) needs a partial or full FAI per AS9102. List the changed characteristics, and run the new FAI on the first part made to rev B.
   - A process change (new source, new machine, new method) can also trigger a partial FAI, per AS9102 and your customer.
   - The AS9102 export (`/drafts/<id>/exports/fai`) produces the forms for the new draft. Mark Form 1 field 14 Partial and give the reason.

## Gaps (from the panel review, G031)

| Gap | Fix |
|---|---|
| No ECO record: reason, requester, effectivity date or serial | Require a `reason` (and optional ECO number and effectivity) when a new revision is created or a released draft is edited. Store it in the audit trail and write it to Carbon with the release. |
| No diff between revisions | `GET /drafts/{id}/diff/{other}` listing changed ops (fields), added and removed characteristics, and changed limits. Show it in the review UI as a compare view. |
| No partial-FAI list | From the diff, list the characteristics added or changed, and pre-fill Form 1 as a Partial FAI with those characteristics only on Form 3. |

Closed since the panel review: answering a question now keeps engineer edits and
flags any conflict as a merge (G020, see the review rules in
[QUICKSTART.md](QUICKSTART.md)), and release writes the approver, time and content
hash to Carbon custom fields with every release (G018, see [carbon.md](carbon.md)).

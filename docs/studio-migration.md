# Moving from the Poisson builder to Praxic Studio

The Poisson experiment builder (`poisson/python/poisson_ui/web`) holds
the history of fixes to Review, tab handling, saving and conflict detection.
Praxic Studio is now a local browser application. Both `praxic studio DIR`
and the earlier `praxic-studio` command use it. The Qt column records the
retired implementation for comparison. Use this checklist
to keep the old lessons while moving. Nothing here requires changing
the Poisson repository.

## Keep using the original unchanged

1. Run `python/poisson_ui/start.sh` in the Poisson
   checkout. It serves <http://127.0.0.1:8766> (`POISSON_UI_PORT`) and
   stops after the last page closes.
2. Keep writing reviews with `poisson_runner.analysis.save_review`. A
   review folder such as `results/amr_estimator_comparison_review` holds
   `cycles.csv`, `branches.csv`, `checks.json`, `digest.md` and
   `chart.html`. Praxic must read these folders. It must not rewrite them.
3. Keep exported standalone Review HTML files. They embed their data and
   remain the reference for how a result looked when it was judged.
4. Run both tools side by side. They use different ports and the new web
   Studio only reads Poisson folders if you point it at them.

## Lessons to preserve

Each row is a behavior that was fixed for a reason. The source column
names the Poisson document that records it.

| Lesson | Poisson source | Qt Studio | Web Studio |
| --- | --- | --- | --- |
| Save checks a revision and returns a conflict instead of overwriting another window's edit | `review_workspace.md`, `architecture.md` | Blocks overwrite from a second editor | Workflow revision hash checked on save, plan and run |
| Multi-file review publish is staged with a marker and rollback | `review_workspace.md` | Never replaces existing HTML | Read only |
| Cached reads verify path, inode, size and mtime | `review_workspace.md` | Not applicable | No cache |
| Failed checks resolve back to the original branch, with a nearby passing branch for contrast | `review_workspace.md` | Results table only | Exact unique scope lookup, no passing neighbor |
| Compare reviews requires unique equal choice tuples, marks interpolation, refuses ambiguous pairs | `review_workspace.md` | Snapshot comparison | Missing |
| Formulas use raw values, are local to a review and never change saved checks | `review_science.md` | Missing | Missing |
| Accuracy target separates Measured from Estimated cost and names failed, missing and unreached rows | `review_science.md` | Missing | Missing |
| A cache hit is not a new timing sample | Runner | Documented, shown | Counts shown. Paired workflows mark each reused stage and withhold fresh timing |
| Joined lines (Line follows a setting) replace branches consistently in charts, fits, pins and tables | `review_views.md` | Missing | Missing |
| Encodings (split, colour, dash, marker) with capped proposals and swap on conflict | `review_architecture.md` | Basic plot | Missing |
| Per-folder view settings, section order and hidden sections survive reload | `review_architecture.md`, `review_workspace.md` | Missing | Missing |
| Script-declared views keep a stable `id`; only user differences override new defaults | `review_workspace.md` | Missing | Missing |
| Offscreen sections draw lazily; scroll bookmark survives late loads | `review_workspace.md` | Not applicable | Single table |
| Drafts, undo history and scroll per tab; dirty close asks Save, Discard, Cancel | `architecture.md` | Undo per window | Graph undo and redo, browser discard prompt |
| Other windows get Reload or Keep mine after a save | `architecture.md` | F5 reload | Missing |
| Export embeds complete data for offline review | `review_workspace.md` | Create HTML, never replaces | Protocol HTML export for Praxic runs |

## Parity gaps in the web Studio

- **Review input.** The read-only loader found 72 branches, 430 cycles
  and 721 checks in the original AMR review. A browser trial followed a
  warning to a matching branch. Full side-by-side parity is still untested.
- **Review views.** Bar chart, table, simple filter and inspector are
  available. [Compare paths](workflow-studio.md#compare-or-replace-a-path)
  checks two paths within one Praxic workflow. Comparing two existing
  Poisson reviews, formulas, accuracy targets, findings and offline
  Poisson export still need the original application.
- **Editing.** The graph edits ports, scientific contracts, modules and
  sweeps. Per-document undo and redo are local to the browser session.
  Independent tabs detect conflicting workflow saves.
- **Run feedback.** Local workflow runs support a stage budget, Stop,
  effective settings checks and before/after evidence. The page shows a
  running indicator. It has no live per-stage progress feed.
- **Python experiments.** Scripts under `experiments/` are listed only.
- **Untested.** Large reports near the 16 MB limit, a second browser
  tab saving concurrently, and a run that outlives the page have no
  recorded trial.

## Acceptance scenarios

Treat a migration step as done only when the matching scenario passes on
real data. Record the result in [decisions](decisions.md) if it changes
a direction.

1. **Same numbers.** Open `results/amr_estimator_comparison_review` in
   the Poisson builder and in the new Review. Every branch count, final
   metric and check verdict matches. Keep a screenshot pair.
2. **Failure trail.** Pick a failed check. Both tools reach the same
   branch and case. The new one does not hide the failure behind a
   joined line.
3. **Compare.** Compare two review folders with one ambiguous pair.
   The new tool refuses that pair rather than guessing, and marks any
   interpolated value.
4. **Cache honesty.** Rerun a workflow fully from cache. The review
   shows cache hits and does not present their times as fresh samples.
5. **Conflict.** Edit the workflow in two tabs, save one, then save the
   other. The second save is refused with a reload instruction and no
   data loss.
6. **Exported evidence.** Open an old Poisson HTML export after the
   migration. It still opens offline and shows the same values. Nothing
   in Praxic rewrote it.
7. **No silent writes.** After opening a Poisson project in Praxic
   without running anything, `git status` in the Poisson checkout is
   clean.
8. **Reload keeps work.** Change view settings, reload the page and
   reopen the folder. Settings return. Clearing browser storage falls
   back to defaults without errors.

## Working order

1. Keep the Poisson builder as the reference for every Review decision.
2. Check read-only loading against the original in scenarios 1, 6 and 7.
3. Port Review behaviors in the order of the table above, each with a
   test of its observable behavior and a matching scenario.
4. Retire a Poisson feature only after its scenario passes in Praxic and
   the result is recorded.

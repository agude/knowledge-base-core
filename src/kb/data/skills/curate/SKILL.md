---
name: curate
description: Write knowledge pages and source records in a curation batch, then validate and publish them.
---

# Curate the knowledge base

Use this skill when the user asks you to curate observations or edit named
pages. The user starts curation. Page edits write to the worktree; `kb curate
finish` validates and publishes the batch. Use the `knowledge-base` skill for
the wiki model, reading, recording facts, and recording gaps or proposals.

## Write pages

Project and system pages have a lead followed by these sections, in order:
`## Status`, `## Open items`, `## Decisions`, `## History`, and `## Related`.
Keep `## Related` last. Replace Status and Open items with `kb edit
supersede` when their values change; it moves the superseded value to History
as a dated, cited entry.

Integrate each update into the section that covers it. Rewrite that section;
do not append a dated update. Write the resulting state, not the steps taken.
Do not put dates in H2 headings. Split a page when it exceeds about 300 lines
or 15 H2 sections.

Use the page template for a lead and Related, or the project template for the
full project and system structure. Replace template placeholders before
finishing; lint treats them as errors. Use `kb edit` to place supplied text in
sections. Do not edit article files by hand.

### Citations

Cite each Decisions and History entry and each fact with an `as of` date using
a named footnote, such as `[^fixture-status]`. Date each top-level Decisions
and History entry. Put the reference beside the claim and include its
definition in the text passed to `kb edit`.

Use one of these definition forms:

- A Markdown link to a `sources/` record, relative to the article, such as
  `[Fixture guide](../../sources/fixture-guide.md)`.
- An inline-code locator under `observations/archived/`, relative to the
  content root, such as
  `` `observations/archived/20260101T000000-00000000.md#2` ``.
- Plain text `Alex, YYYY-MM-DD` for a fact Alex supplied.

Lint checks that the named footnote exists and that each dated entry or `as of`
sentence cites it. Fenced and indented code blocks are skipped.

### Page commands

- `kb new knowledge/fixtures/sample-project.md --template project --title "Sample Project"` — create a project page in an open page batch.
- `kb edit meta ARTICLE KEY [VALUE... | --unset | --add ALIAS | --remove ALIAS]` — change a page title or aliases.
- `kb curate start --pages knowledge/fixtures/sample-project.md [--title TEXT]` — open a batch scoped to named pages.
- `kb edit replace ARTICLE#SECTION` — replace a complete section with text from standard input.
- `kb edit supersede ARTICLE#SECTION --text NEW_TEXT --history ENTRY --cite LABEL=TARGET` — replace a value and add its dated citation to History.
- `kb mv OLD NEW [--title NEW_TITLE]` — move a page and update its links and open-question references.
- `kb rm PATH` — remove a page after clearing inbound links and open-question references.
- `kb edit extract ARTICLE#SECTION --to PATH [--title T] [--summary TEXT]` — move a section to a new page and leave a linked summary.
- `kb edit merge FROM INTO [--under HEADING]` — combine two pages and update links and open-question references.
- `kb record add --title T --date YYYY-MM-DD --origin TEXT [--slug SLUG] [--file PATH | -]` — add an immutable source record to the batch.
- `kb record supersede OLD NEW` — mark an older source record as replaced by a new one in the batch.
- `kb curate status RUN` — inspect batch progress and publication state.
- `kb curate next RUN [--query TEXT]` — inspect the next selected observation and related context.
- `kb curate complete RUN FILENAME --disposition incorporated LOCATOR...` — record where an observation was incorporated.
- `kb curate defer RUN FILENAME --reason TEXT` — defer an unchanged observation for later review.
- `kb curate drop RUN FILENAME --reason TEXT` — drop an observation another writer changed or removed.
- `kb curate abandon RUN` — remove an untouched batch or clear refs left by a skipped batch commit.
- `kb lint --stale [N]` — list the oldest dated facts in Status and Open items.
- `kb curate finish [RUN] [--no-push]` — validate, commit, and publish a settled batch.
- `kb curate rebase RUN SHA` — put a reviewed batch on the exact commit named by its full SHA.

`kb curate start --pages` requires a clean worktree, selects no observations,
and does not synchronize with origin. Include each existing page you plan to
edit; `kb new`, `kb mv`, `kb rm`, `kb edit extract`, and `kb edit merge` add
their affected pages to the batch. `finish` commits the page changes once.

Use `kb edit replace ARTICLE#top` to replace the lead between the H1 and the
first H2. `kb edit supersede` requires an open batch and a numbered section;
use `--text -` to read the replacement text from standard input. It creates
the History entry and footnote definition in the same edit. Keep each label's
definition stable so earlier citations retain their meaning.

Source records live under `sources/`. Use `record add` for a new dated record
and `record supersede` to link its replacement. `record supersede` does not
edit either record's content. Keep observations and facts in their proper
places as described in the `knowledge-base` skill.

To correct a source record from the latest commit, verify that the commit has
never been pushed and that the index has no unrelated changes. Run
`git reset --soft HEAD~1`, edit and stage the correction, then commit again.
The hook checks the correction during `git commit --amend`.

## Curate observations

For a pending-observation run, start with a byte budget. Use `status` to inspect
progress and `next` to read the selected observation with matching KB context.
Research and record durable state using the `knowledge-base` skill. Complete
each item with its destination, defer it when more information is needed, or
drop it when another writer changed or removed it. A batch can hold only part
of the queue; after finishing, start another batch until the queue is empty or
all remaining items need later work.

## Hand edits and publication

Alex may edit and commit `knowledge/` directly. Treat his text as authoritative
and never overwrite it. If new evidence contradicts a hand edit, preserve the
hand edit and record an open conflict question for the affected page and
heading; see the conflict command in the `knowledge-base` skill.

When a batch overlaps an upstream hand edit, `kb curate finish` refuses and
prints the full commit SHA and a `git diff` command. Review the exact commit
and page named by the refusal:

```sh
git diff BASE..SHA -- PAGE
```

Keep Alex's text. Reconcile an open batch in the worktree; if the batch is
already committed, make the reconciliation a normal commit on top of it. Then
run the exact reviewed command:

```sh
kb curate rebase RUN SHA
```

If Git stops during that rebase, resolve the files, stage them, run
`git rebase --continue`, then rerun `kb curate rebase RUN SHA`. Finish the
batch after the reviewed rebase completes.

While a batch commit is unpublished, `kb sync` does not integrate changes and
every `kb curate start` mode refuses and prints `kb curate finish RUN`. Finish
the existing batch before syncing or starting another one.

`kb curate abandon RUN` removes an uncommitted batch only when the index is
clean, every observation is still pending, the manifest is the only dirty
worktree path, and no member has a completion, defer, or drop decision. Settle
the remaining members and finish a batch that has recorded a decision. After
`git rebase --skip` removes a batch commit, abandon clears its refs only when no
linked worktree has that run's manifest.

`finish` refuses pending or interrupted work, staged changes, files outside
the batch, and lint errors that block publication. Review the refusal and
resolve its cause before retrying. Use `--no-push` only for a requested local
commit or offline work; a later finish checks upstream changes before
publication.

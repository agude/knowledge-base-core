---
name: curate
description: Curate pending observations and edit knowledge pages in a curation batch, then validate and publish them.
---

# Curate the knowledge base

Use this skill when the user asks you to curate pending observations or edit
named pages. The user starts curation. Do not start a batch or edit pages
during ordinary work. Page edits stay in the worktree until
`kb curate finish` validates, commits, and publishes the batch. Use the
`knowledge-base` skill for reading, recording facts and gaps, and proposals.

## Page model and writing rules

The KB is a wiki for Alex and agents. Give each project, system or device,
person, organization, place, or recurring topic its own page when two or more
pages reference it or when it has changing state. Otherwise, keep it in a
section of its parent page. Summarize an entity in one sentence of context and
a link to its page. Give each mutable fact exactly one home.

Write `as of YYYY-MM-DD` beside facts that change. Readers use the date to
judge freshness. Do not record counts or other facts that decay silently.

Project and system pages have a lead followed by `## Status`,
`## Open items`, `## Decisions`, `## History`, and `## Related`, in that
order. Keep `## Related` last. Put each update in the section that covers it.
Rewrite the section to state the resulting state; do not append a dated update.
Do not put dates in H2 headings. Split a page when it exceeds about 300 lines
or 15 H2 sections.
Use `kb edit supersede` when Status or Open items values change and the old
value should remain in History.

Use the page template for a lead and Related, or the project template for the
full project and system structure. Replace template placeholders before
finishing; lint treats them as errors. Use `kb edit` to place supplied text in
sections. Do not edit article files by hand, except to resolve conflict markers
during a stopped rebase.

## Citations

Start each top-level Decisions and History entry with a date. Cite each entry
and each fact with an `as of` date using a named footnote, such as
`[^fixture-status]`. Put the reference beside the claim and include its
definition in the text passed to `kb edit`.

Use one of these definition forms:

- A Markdown link to a `sources/` record, relative to the article, such as
  `[Fixture guide](../../sources/fixture-guide.md)`.
- An inline-code locator under `observations/archived/`, relative to the
  content root, such as
  `` `observations/archived/20260101T000000-00000000.md#2` ``.
- Plain text `Alex, YYYY-MM-DD` for a fact Alex supplied.

Use the archived observation locator while the observation is still pending.
Lint checks the pending copy until completion moves it to the archive. Do not
cite a pending path. Use a section number or heading slug in source and
observation locators.

Lint checks that each named footnote exists and that dated entries and
`as of` sentences cite it. Fenced and indented code blocks are skipped.
Include definitions for new references in the text passed to `kb edit`; it
stores definitions after the last section and removes definitions whose last
reference is deleted.

## Page commands

- `kb curate start --pages knowledge/fixtures/existing-page.md [--title TEXT]` — open a page batch. The example path must already exist.
- `kb new knowledge/fixtures/sample-project.md --template project --title "Sample Project"` — create a project page in the open batch.
- `kb edit meta ARTICLE title "New title"` — change a page title.
- `kb edit meta ARTICLE aliases --add ALIAS` — add an alias.
- `kb edit meta ARTICLE aliases --remove ALIAS` — remove an alias.
- `kb edit meta ARTICLE FIELD --unset` — remove deprecated `ttl`, `verified`, `sources`, `conflict`, `kind`, `private`, or `recheck` metadata after migrating its content.
- `kb edit replace ARTICLE#N` — replace a numbered section with text from standard input.
- `kb edit replace ARTICLE#top` — replace the lead between the H1 and first H2.
- `kb edit append ARTICLE#N` — append paragraphs to a numbered section.
- `kb edit insert ARTICLE --after FRAGMENT` — insert sections after an anchor; use `--before` to insert before it.
- `kb edit move ARTICLE#N --after FRAGMENT` — move a section; use `--before` to move it before an anchor.
- `kb edit remove ARTICLE#N` — remove a section.
- `kb edit supersede ARTICLE#N --text NEW_TEXT --history ENTRY --cite LABEL=TARGET` — replace a value and record the old value in cited History.
- `kb mv OLD NEW [--title NEW_TITLE]` — move a page and update references.
- `kb rm PATH` — remove a page after clearing references to it.
- `kb edit extract ARTICLE#N --to PATH [--title T] [--summary TEXT]` — move a section to a new page and leave a linked summary.
- `kb edit merge FROM INTO [--under HEADING]` — combine two pages.
- `kb record add --title T --date YYYY-MM-DD --origin TEXT [--slug SLUG] [--file PATH | -]` — add a source record.
- `kb record supersede OLD NEW` — mark one source record as replaced by another.
- `kb lint --records-since FULL_SHA [--until FULL_SHA] --git-dir BARE` — check source-record immutability (V5) for each commit in the range; the range ends at the bare repository's HEAD by default.

The `--pages` path must name an existing page. Start a page batch before
creating a new page; `kb new` adds the new page to the batch. A page batch
requires a clean worktree, selects no observations, and does not synchronize.
Do not combine `--pages` with `--max-bytes` or `--no-sync`.
For the first page in an empty knowledge base, run `kb new` inside an
observation batch. You can also create and commit one page by hand, then
open a batch with `--pages` naming that page.

List the existing pages named on the command line in `kb curate start
--pages`, including both pages for `merge`. `mv`, `extract`, and `merge`
automatically enroll the pages whose backlinks they rewrite. A move
destination must be unused. Before `rm`, clear inbound links and
open-question contexts or targets.

Extract and merge refuse pages whose front matter has the legacy `sources`
field. Convert its provenance to footnotes, then run
`kb edit meta ARTICLE sources --unset` before extracting or merging. For
merge, do this for both pages when needed. Review any open questions whose
contexts or conflict targets the commands report.

For `replace`, the locator is a numbered section (`ARTICLE#N` or
`ARTICLE#N.M`). The replacement text must start with a heading at the
section's level. For `ARTICLE#top`, supply lead prose without H2 or H3
headings. `append` adds paragraphs before any H3 in the selected section.
`insert` and `move` take exactly one of `--after` or `--before`; their
anchor is a section number, or `top` with `--after` for a new first H2.

For a source-record correction in the latest commit, verify that the commit
has never been pushed and that the index has no unrelated changes. Run
`git reset --soft HEAD~1`, edit and stage the correction, then run
`git commit -C ORIG_HEAD`, which reuses the original commit message. The
content hook checks the correction during that commit.
`kb record supersede` writes front-matter fields to both records.

## Supersede a value

Use `kb edit supersede` when a value changed and its old value belongs in
History. It replaces the section body with `--text` (without a heading),
appends the agent-written `--history ENTRY` under `## History`, adds
`[^LABEL]` to that entry, and prunes the old value's footnote when no
reference remains. `ENTRY` must start with `YYYY-MM-DD` and state the old
value. Use `kb edit replace` when no old value needs to be preserved.

Supersede requires an open batch and a numbered section; it refuses `#top`
and the `## History` section itself. Use `--text -` to read the replacement
from standard input. `--cite LABEL=TARGET` uses one of the citation forms
above. An existing label can be reused only when its definition is identical.
Each edit prints the locators it wrote and any section it renumbered. Use the
printed locator for completion.

Run `kb lint PAGE...` on every changed page after editing and before
`kb curate finish`. Also run lint after `mv`, `rm`, `extract`, or
`merge`.

## Curate observations

Start the normal observation batch with a byte budget. This synchronizes
before selecting pending observations. Use `--no-sync` for offline work.

- `kb curate start --max-bytes N [FILENAME...]` — select pending observations up to the byte budget.
- `kb curate start --no-sync --max-bytes N [FILENAME...]` — select locally without synchronizing.

Use the RUN printed by the command in later commands. The budget counts the
UTF-8 bytes shown by `next`; supplied filenames keep their order.

### Stale and request batches

- `kb curate start --stale N` — open a local page batch over up to N pages with the oldest `as of` dates in Status and Open items.
- `kb curate start --observation ID [--no-sync]` — open a batch with exactly one pending observation, without a byte budget.

Run `kb sync` before `--stale`; it does not synchronize, and `--no-sync` is a
usage error. `next` shows current dates, so a superseded fact drops off the
list. When `kb links ARTICLE --mentions` reports claims on pages outside the
stale batch, note them and update them in a following `--pages` batch after
finishing. Use `--observation ID` for a request recorded as an observation;
ID is a filename, stem, or `observations/pending/NAME.md`. Archived
observations and transcripts selected by triage are refused. These start modes
are separate from `--pages` and explicit filenames.

Use `kb curate status RUN` to inspect progress and publication state, and
`kb curate next RUN [--query TEXT]` to read the next observation with related
KB context. A title such as `Session transcript (2 messages)` matches nothing
without a useful `--query`; supply a query that describes the transcript's
work.

For a transcript, `next` replaces shell-command blocks with stubs. Read a
stub with the printed locator, for example
`kb read observations/pending/FILE.md#N`, to display that message with its
commands in full. Read it only when a command contains a fact the transcript
text relies on. The stub locator is pending; read that path as printed.

If a command is interrupted, run `kb curate status RUN` first. Repeat the
exact recovery command that `status` prints, then inspect the batch again.
Never start a new batch over an unsettled one. If the state remains stuck,
run `kb doctor` and follow its recovery hint.

Read the whole observation and check existing pages, evidence, and open
questions with the `knowledge-base` skill. Verify time-sensitive claims with
current sources. Do not copy secrets or temporary task details into pages.
When a fact changes, run `kb links ARTICLE --mentions`; read the reported
sections and update every affected claim in the same batch. Links to headings
in knowledge pages use heading slugs, for example `nas.md#restart-order`,
not numbered fragments.

For an incorporated fact, use `kb edit` to place the text, then pass the
printed locator to `complete`. Cite Decisions and History entries and facts
with an `as of` date as described above.

Settle each observation with exactly one outcome:

- `kb curate complete RUN FILENAME --disposition incorporated LOCATOR...` — use when the durable fact is now in a page. A locator can name the whole article or a readable section.
- `kb curate complete RUN FILENAME --disposition duplicate LOCATOR...` — use when a page already records the same fact. Name a numbered section.
- `kb curate complete RUN FILENAME --disposition ephemeral --reason TEXT` — use when the observation has no durable value; give a brief, single-line reason.
- `kb curate defer RUN FILENAME --reason TEXT` — use when more research or a later decision is needed and the input is unchanged.
- `kb curate drop RUN FILENAME --reason TEXT` — use only when another writer changed or removed the selected input; explain what happened.

Incorporated and duplicate outcomes can name multiple destinations. Use
`kb curate abandon RUN` only for an untouched batch; settle and finish a
batch after recording any member outcome. If a
completed member has the wrong destinations, correct it before finishing with
`kb curate amend RUN FILENAME LOCATOR...`. `amend` replaces destinations
before the batch is committed. A committed batch cannot be amended.

After all observations are settled, review `kb curate status RUN`, run
`kb lint` on changed pages, and finish with `kb curate finish RUN`. Finish
validates and commits the batch. If the byte budget did not select the whole
queue, start the next batch after this one finishes. Repeat until
`start` reports no pending observations or every remaining item needs later
work.

Use `kb curate triage` to archive pending session transcripts that curation
skips. Add `--dry-run` to list matches without changing files.

## Resolve hand-edit overlaps

Alex may edit and commit `knowledge/` directly. Treat his text as authoritative
and never overwrite it. If new evidence contradicts a hand edit, keep the
hand edit and record a conflict question for the affected page and heading; see
the `knowledge-base` skill.

When a batch overlaps a hand edit, `kb curate finish` refuses and prints the
commit SHA and a `git diff` command. Review the exact commit and page it names
with `git diff BASE..SHA -- PAGE`. Keep the hand edit authoritative. For an
open batch, reconcile the page in the worktree; if the batch is committed, make
the reconciliation a normal commit on top of it. Then run the exact
`kb curate rebase RUN SHA`
command printed by `finish`.

After an upstream rewrite, finish lists outgoing commits it cannot publish,
including commits below the batch. Review the exact upstream SHA and inspect
each listed commit with `git show COMMIT`. Run
`kb curate rebase RUN SHA [--keep COMMIT ...]` with one `--keep COMMIT` for
each commit that is your own work. If you cannot tell whether a listed commit
is your own work, stop and ask the user. Rebase replays the selected commits
in their original order, then the unpublished batch commits in their original
order. It drops the other outgoing commits,
prints the previous tip, and gives a `git cherry-pick` command for each
dropped commit. Use `--keep` only after a detected rewrite. A plain Git rebase
can replay commits that origin dropped.

If Git stops during the rebase, resolve the conflicts, stage the files, and
run `git rebase --continue`. Rerun the same `kb curate rebase` command with
the same `--keep` arguments to record the replay, then finish the batch.
Resolving conflict markers during a stopped rebase is the only time to edit
article files by hand.

If `git rebase --skip` dropped a batch commit, `kb curate abandon RUN` clears
the batch's refs. It refuses while a rebase is in progress or while any
branch commit, stash, or linked worktree still holds the batch manifest.

While a batch commit is unpublished, `kb sync` does not integrate changes and
every `kb curate start` mode refuses. Finish the existing batch before
syncing or starting another one. Use `--no-push` only for a requested local
commit or offline work; a later finish checks upstream changes before
publication.

---
name: curate
description: Curate pending observations, selected pages, and source records; validate changes and publish the batch.
---

# Curate the knowledge base

The user starts a curation run. Use this skill only when the user asks you to
curate. Curation edits articles in the content repository and publishes each
batch in one commit. An observation run continues through successive batches until the
pending queue is empty; see "Repeat until the queue is empty".

## Curate named pages

When the user asks for work on named pages, start from a clean worktree.

```sh
kb curate start --pages knowledge/a.md --title "Update the project pages"
kb new knowledge/b.md --template project --title "Project B"
kb edit meta knowledge/a.md ttl --unset
kb edit replace knowledge/b.md#top < lead.txt
kb curate status RUN
kb lint knowledge/a.md knowledge/b.md
kb curate finish RUN
kb curate rebase RUN SHA
```

Use the printed run ID for `RUN`. The batch includes the named pages and any
new pages. `start --pages` selects no observations and does not synchronize with
origin. Use `kb edit`
for content, `kb edit meta ARTICLE title TITLE` for the front-matter title,
and `kb edit meta ARTICLE aliases ALIAS...` for the alias list. Use `--add`
or `--remove` to change one alias. Use `--unset` for `ttl`, `verified`, or
`sources`. A title edit updates the H1 if it matches the old title and
prints a note otherwise. Lint warns when the H1 differs from the front-matter
title. The content hook stamps `updated`.

Choose the `page` template for a lead and Related, or `project` to include
Status, Open items, Decisions, and History. Replace the template placeholder
with `kb edit replace ARTICLE#top`. The placeholder is a lint error that
blocks both the content pre-commit hook and `kb curate finish`; `kb new`
prints a reminder to replace it. If no page or source record changed,
`kb curate finish` deletes the local manifest and closes the batch without
publishing. Review lint findings as part of this check. Lint error
V4 lists pages that share a front matter title or alias, ignoring case and
runs of whitespace.

## Add and supersede source records

Keep dated research and imported documents in `sources/`. Add a record to the
open observation batch when it belongs to that work. Otherwise, start a page
batch so `kb curate finish` commits it with the related page:

```sh
kb curate start --pages knowledge/AREA/page.md --title "Add research record"
kb record add --title "Vendor guide" --date 2026-10-14 \
  --origin "Vendor documentation" --file research.md
kb record supersede sources/2026-10-01-vendor-guide.md \
  sources/2026-10-14-vendor-guide.md
kb curate finish
```

`record add` writes `title`, `date`, `origin`, and today's `synced` date.
Trimmed titles generate NFC slugs with collapsed hyphen runs and a limit
of 100 UTF-8 bytes. A collision adds `-2`, `-3`, and so on. Use
`--slug SLUG` for an exact, unused slug. Use dates through tomorrow.
The writer checks the batch before reading standard input, caps the UTF-8
body at 2 MB (2,000,000 bytes), normalizes CRLF to LF, and scans supplied
text before taking the writer lock. Use `--file PATH` to read from a file.

`record supersede OLD NEW` adds `superseded_by: sources/NEW.md` to OLD and
`supersedes: sources/OLD.md` to NEW. Use full content-relative paths or
filenames under `sources/`. NEW must have been added in the same batch
and have no `superseded_by` field. OLD must not already have `supersedes`
pointing to NEW. The hook and finish check V5 against
the staged snapshot. Existing Markdown records allow only a new
`superseded_by` field pointing to another regular staged Markdown record
under `sources/`. Use the literal path without quotes or comments.
Hand-added Markdown records need closed front matter and all four fields
written by `record add`. Use YYYY-MM-DD for both dates. A `supersedes`
backlink must resolve. A new record cannot name the same record in both
`supersedes` and `superseded_by`. Type changes to symlinks are rejected for
all paths under `sources/`, including non-Markdown entries.

To correct a record added in the latest commit, verify that the commit
has never been pushed and that the index has no unrelated changes. Run
`git reset --soft HEAD~1` to keep the changes staged and move HEAD to the
parent. Edit the record, stage the correction, and commit again. V5
compares the proposed snapshot to HEAD, including during
`git commit --amend`.

To move a named page, run `kb mv OLD NEW [--title NEW_TITLE]` with paths
under `knowledge/`. The command updates incoming links in knowledge pages and
open question bodies, relative links in the moved page, matching open question
contexts, and conflict targets that point into the moved page. It preserves
query strings and fragments and adds affected files to the page batch. A title
change also rewrites a conflict target on an H1 when the heading changes. Use
`--title` to change the front-matter title, preserve
the old title as an alias, and update an H1 that matches the old title. The
command reports a distinct H1. Run `kb rm PATH` to remove a named page.
It ignores self-links. Remove or redirect any backlinks it lists and change
the contexts or conflict targets of listed open questions, or resolve them
before retrying. Links in `sources/` and resolved questions are exempt from the
deletion check. Run lint on the affected pages and finish the batch.

Convert legacy `sources` in front matter or section markers that supply
provenance for the moved content to footnotes before extracting or merging.

To split out a section, run `kb edit extract ARTICLE#SECTION --to PATH
[--title T] [--summary TEXT]`. Include ARTICLE in the page batch and use
an unused path under `knowledge/` for PATH. The command places the section's
prose in the new page's lead, moves subsections and cited footnotes, leaves a
linked summary, and rewrites inbound links to the moved headings. Supply a
summary or replace the default placeholder before finishing. The default
placeholder is a lint error that blocks the hook and finish; extract prints a
reminder to replace it. Review the contexts of
any open questions that extract lists. Conflict targets for moved headings are
rewritten to the extracted page.

To combine duplicate pages, include both pages in `start --pages` and run
`kb edit merge FROM INTO [--under HEADING]`. The command moves content
into INTO, keeps FROM's title and aliases as aliases, and rewrites inbound
links and open question contexts. Conflict targets for moved headings point to
their new anchors. If FROM's lead becomes a heading, its
sections nest under it and whole-page links to FROM point to that anchor.
Merge refuses nesting below H6. It renames colliding footnote labels and
removes FROM. Both commands add the affected files to the page batch.

Run lint on the affected pages. V3 checks inbound links across all knowledge
pages and reports orphans within the selected paths. Review newly orphaned
pages and changed pages that are still orphans in the `kb curate finish`
output.

## Start or resume a batch

Start by synchronizing with the remote and selecting a bounded set of pending
observations:

```sh
kb curate start --max-bytes 65536
```

Use the `RUN` printed by the command in every later command. The byte budget
counts the UTF-8 bytes that `next` shows for each observation, including front
matter, so a session transcript counts its curation view. Automatic selection follows creation date; supplied filenames keep
their order. `start` requires a clean worktree and synchronizes with `origin`
before it creates an observation batch. If another batch commit is unpublished,
every start mode refuses and prints `run: kb curate finish RUN`. Use
`kb curate start --no-sync --max-bytes N` for an observation batch that does
not synchronize. `kb curate start --pages` also does not synchronize.

The manifest records `base_commit` but no per-clone upstream state. Each clone
stores that state in `refs/kb/curate/RUN/upstream` and
`refs/kb/curate/RUN/base`. Every start mode records the creation commit in
`base` and records the tracking commit in `upstream` when available. Git
updates both refs together when both commits are available. Observation
manifests use schema version 3. Page manifests use version 4. Refs keep their
commits alive until publication or abandonment.
`kb curate abandon RUN` removes an uncommitted batch only when the index is
clean, every observation member is still pending, and the manifest is the only
dirty worktree path. It refuses if any member has a recorded completion
(including an interrupted completion), defer, or drop decision; finish that
batch instead. If `git rebase --skip` removes a batch commit and its manifest,
`kb doctor` points to `kb curate abandon RUN`; abandon clears the batch refs
when no linked worktree has the manifest. `drop` always
requires `RUN FILENAME --reason TEXT` and keeps the batch open.

Harvest skips Codex auto-approval reviewer sessions.

Inspect progress and the next item with:

```sh
kb curate status RUN
kb curate next RUN
```

`status` shows batch progress and publication state without contacting the
remote. `next` prints the observation, up to three matching curated sections,
and up to five related open questions. Use `--query TEXT` when a different
query better describes the observation.

For a session transcript, `next` prints a curation view. Every message keeps
its text, but shell commands are replaced by stubs such as:

```text
[38 command(s) in messages 120-158, 41 KB: rg x12, sed x9, patch x4, uv x3, git x2, 8 more. Read with: kb read observations/pending/FILE.md#N, N 120-158]
```

The transcript keeps no tool output, so a command rarely holds a durable fact
by itself; the next message usually says what happened. Read a command with
`kb read observations/pending/FILE.md#N` only when the text points at a value
that the command holds and the fact depends on, such as a flag, path, setting,
query, or version. Do not read stubs to reconstruct work that the text already
reports.

If a prior command was interrupted, run `status` first. When it prints an
exact recovery command for an archive intent, repeat that command exactly.
Then inspect the batch again before continuing. Do not recreate a batch over
an unsettled one.

## Process each observation

Read the whole view and the context from `next`. Use `kb recall`,
`kb evidence`, and `kb questions` to check for existing knowledge, supporting
evidence, and open questions. Verify time-sensitive claims against current
sources. Preserve durable facts, decisions, and useful attribution. Do not
copy secrets or temporary task details into articles.

When a fact changes, use `kb links ARTICLE --mentions` to find pages that link
to the article or name its title or aliases. Read the matching sections and
update every affected claim in the same batch.
Use heading slugs in Markdown links to knowledge pages, for example
`[Restart order](nas.md#restart-order)`. A numeric fragment can name a heading
slug such as `#2024`. Numbered section locators work in links to records under
`observations/` and `sources/`, and in commands such as `kb read` and `kb edit`.

For an incorporated fact, write the text and let `kb edit` place it. Do not
splice text into article files by hand. Pass the text on stdin:

```sh
kb edit replace ARTICLE#N    # rewrite a whole section; use this to edit an entry
kb edit append ARTICLE#N     # add paragraphs or bullets at the end of a section
kb edit replace ARTICLE#top  # rewrite the lead between the H1 and the first H2
kb edit supersede ARTICLE#N --text - --history ENTRY --cite LABEL=TARGET
kb edit insert ARTICLE --after N     # add a new section; --after top for the first H2
kb edit move ARTICLE#N --after M     # reorder or regroup sections
kb edit remove ARTICLE#N
```

To change one bullet or add an entry mid-section without preserving an old
value, read the section with `kb read`, rewrite the whole section, and `replace`
it. Several headings in the text split a section that is too long. `replace`
strips valid legacy section markers from stdin, including markers copied from
`kb read`.

When a value changes and its previous value should remain in the page's
History, use `kb edit supersede` instead of `replace`. The command replaces the
selected section body, adds `ENTRY` as a dated list item under `## History`,
and creates a footnote reference and definition from `LABEL=TARGET`. It creates
`## History` before `## Related` if needed. `ENTRY` starts with a valid
`YYYY-MM-DD` date followed by a nonword, nonhyphen character or the end of the
entry. When History already ends in a list, supersede reuses its marker and
tight or loose spacing; ordered lists continue with the next number and keep
their delimiter. `TARGET` is a Markdown link to a `sources/` record, an
inline-code locator under `observations/archived/`, or `Alex, YYYY-MM-DD`.
Pending observation locators are refused with the archived path to use.
`--text -` reads the new section text from stdin. Supersede requires an open
curation batch; use a page batch when the work is not part of observation
curation. It takes a numbered section and refuses `#top` or `## History` itself.
It refuses headings in `ENTRY` or `TARGET`. An existing `LABEL` can be reused
only when its definition text is identical, so older citations retain their
meaning. `curate finish` commits the batch. Each edit prints the locators it
wrote and any section it renumbered.
Use the printed locator for completion.

Completion records the observation's destinations in the batch manifest.
A commit hook sets `updated` to today's UTC date on staged articles when
needed. Add a plain-text `as of YYYY-MM-DD` next to facts that change.
Use `kb lint --stale [N]` to find the oldest dated facts in Status and
Open items.

Cite Decisions entries, History entries, and facts with an `as of` date.
Put a named footnote reference beside the claim, for example
`[^invoice-paid]`. Include its definition in the text you pass to `kb edit`.
The edit puts definitions after the last section and keeps definitions shared
by other sections. Supplying a definition with an existing label updates it
for every section that cites it. Use any of these citation forms as the
definition body:

- A Markdown link to a `sources/` record, relative to the article.
- An inline-code observation locator such as
  `observations/archived/20261014T205754-bd258adc.md#3`, relative to the
  content root. Use the archived path before `kb curate complete` moves the
  file. Lint checks the pending copy until the archived file exists and
  reports citations that use a pending path as errors. Use a section number
  or heading slug when citing a section.
- Plain text `Alex, YYYY-MM-DD` for a fact Alex supplied.

Lint V8 checks top-level list items under Decisions and History, including
items in their H3 subsections. Each item starts with a valid date followed by
a nonword, nonhyphen character or the end of the entry. Each item cites a
footnote; nested items are part of their parent, and a reference anywhere in
the item satisfies the citation rule. Each sentence containing `as of
YYYY-MM-DD` cites a footnote in its Markdown paragraph or table cell. Fenced
and indented code blocks are skipped. Normal lint and the hook skip V8 on pages
with retired fields or section markers; `kb lint --strict` checks every page.

```markdown
The invoice is paid in full as of 2026-10-14.[^invoice-paid]

[^invoice-paid]: [Receipt](../../sources/2026-10-14-3gen-receipt.md)
```

Indent continuation lines by four spaces. `kb read` and `kb recall` show
definitions after the sections that cite them. `kb lint` checks article
structure, metadata, local links, and footnotes before publication. Pass
paths, `--verbose`, or `--strict` to see every warning. With no paths or
flags, lint counts warnings by kind. Legacy section markers and front-matter `sources`,
`ttl`, `verified`, and `conflict` produce deprecation warnings.
V6 validates open question contexts and conflict metadata. Conflict targets
must resolve to heading slugs in `knowledge/`, and claim sources can name
`sources/` records, archived observation paths (including a matching pending
copy), or `Alex, YYYY-MM-DD`. Target and claim source paths normalize `.` and
`..` within their area. With PATH, lint checks only questions whose
context or target is under the selected path. The content hook validates
changed questions against the staged snapshot and reads their named target and
claim blobs. When a knowledge, source, or observation path is removed, the hook
also validates open questions that cite it, including archived observation
locators that relied on a pending copy. Moving a question to its resolved path
does not trigger a content search. The retired front-matter `conflict` flag
only warns; it no longer marks article headers as conflicted.

Settle each item with exactly one outcome:

```sh
kb curate complete RUN FILENAME --disposition incorporated LOCATOR...
kb curate complete RUN FILENAME --disposition duplicate LOCATOR...
kb curate complete RUN FILENAME --disposition ephemeral --reason TEXT
kb curate defer RUN FILENAME --reason TEXT
kb curate drop RUN FILENAME --reason TEXT
kb curate abandon RUN
```

If a recorded destination is wrong, correct it before finishing:

```sh
kb curate amend RUN FILENAME LOCATOR...
```

Use `incorporated` when the durable fact is in an article. It accepts a whole
article or readable section. Use `duplicate` when the article already records
the same fact; name a numbered section. Both outcomes accept multiple
destinations. Use `ephemeral` when the observation has no durable value; give a
brief, single-line reason. Use `defer` when more research or a later decision
is needed and the input is unchanged. Use `drop` only when another writer
removed or changed the selected input; explain what happened. Defer and drop
reasons and completion destinations are checked for possible secrets.

An untouched batch can be abandoned with `kb curate abandon RUN`. The command
removes its manifest and local review refs only when the index is clean, every
observation member is still pending, and the manifest is the only dirty
worktree path. A batch with a
recorded member decision must be finished after its remaining members are
settled. `kb curate drop RUN FILENAME --reason TEXT` drops one changed or
missing input and does not abandon the batch or remove its review refs.

Resolve an open question with `kb resolve QUESTION --answer TEXT
--destination LOCATOR` when evidence supports an answer, or use `--obsolete`
when the question no longer applies. `kb curate finish` commits question
moves made during the open batch. The resolve output names the run to finish.
Outside an open batch, `kb resolve` commits the move itself and requires any
destination article to exist in HEAD with no uncommitted changes.

## Finish and publish

After every selected item is completed, deferred, or dropped, review `status`,
run `kb lint` on changed articles, and finish the batch:

```sh
kb curate status RUN
kb curate finish RUN
```

`finish` renumbers a destination whose section moved when its heading is still
unique, and names `kb curate amend` for any other changed destination. The
commit message uses heading slugs for section destinations and keeps the
numbered locator when the slug is empty. Repeated slugs receive numeric
suffixes in article order.
Before committing, `finish` compares changed `knowledge/` pages with paths
changed by local commits since the reviewed base and commits from the fetched
`origin/BRANCH`. Finish uses `refs/kb/curate/RUN/base` when it is an ancestor
of HEAD. Otherwise it uses the manifest's `base_commit`. Git rename detection
checks old and new paths. A deletion or
rename on either side also overlaps when a changed page on the other side links
to the removed path. The refusal lists each page, the full local HEAD or
upstream commit SHA, the commit subject, and a `git diff` command. An open
batch's local overlap names `HEAD`; a committed batch's local overlap names the
batch commit's parent. A missing base commit or rewritten upstream history
refuses the check. Non-overlapping changes rebase and publish.

Review each reported change against the exact commit it names:

```sh
git diff BASE..SHA -- PAGE
```

Keep the hand edit authoritative. For an open batch, reconcile the page in the
worktree. If the batch is already committed, make the reconciliation a normal
commit on top of the batch. Then run the exact command printed by `finish`:

```sh
kb curate rebase RUN SHA
```

`kb curate rebase RUN SHA` fetches origin and checks for new overlapping
changes after `SHA`. It commits an open batch with the validation and message
from `finish --no-push`. When the last `upstream` shares history with HEAD,
rebase uses it to select the local commits to replay onto `SHA`. This keeps
unpushed local commits and leaves dropped upstream commits out of the new
branch. With no usable `upstream` ref, it uses a plain rebase onto `SHA`.

After a history rewrite, review the exact upstream SHA that finish names, then
run the printed command. When `git rebase` stops, it does not record the
reviewed SHA in the refs. Resolve the files, stage them, and run
`git rebase --continue`. Once it completes, rerun
`kb curate rebase RUN SHA`; the command finds the batch already on `SHA` and
records the refs. Then run `kb curate finish RUN`. A
successful reviewed rebase records the reviewed SHA in `base` and the fetched
tip in `upstream`. A refusal or abort after an upstream rewrite preserves the
previous upstream comparison point. If `upstream` is missing, finish uses the
pre-fetch tracking commit or the parent of the earliest unpublished batch
commit it can identify. If another fetch already recorded the rewrite, the
tracking reflog can supply the previous upstream commit.

After an automatic rebase, finish records the checked commit in both refs
before pushing. If the push fails, finish keeps the rebased commits and
checks from that commit on retry. Without origin, rebase releases both refs.

`--no-push` checks local commits but does not fetch. With origin configured, a
later `finish` checks upstream changes before publishing the local commit.
Without origin, `finish --no-push` is publication and there are no unpublished
batches. A failed fetch still checks local commits, then leaves the batch commit
unpublished. `kb sync` records a held outcome and does not integrate while a
batch commit is unpublished; `kb doctor` names that batch and points to
`kb curate finish RUN`. Doctor uses the same finish hint for a held sync. It
also names curation refs retained by a committed
batch; finish checks publication and clears those refs when the batch is
published. A ref is orphaned only when no linked worktree has its manifest;
doctor points to `kb curate abandon RUN` to clear an orphaned ref.
Every `kb curate start` mode refuses and prints `run: kb curate finish RUN`. Repeat
`kb curate finish RUN` when the remote is reachable; it checks upstream changes
before rebasing. If publication fails after the local commit, resolve the reported cause and repeat
`kb curate finish RUN`; it checks again and resumes the existing commit without
making another curation commit. Use `--no-push` only when the user requests a
local commit or the machine is offline. A later `finish` publishes it after
checking upstream.

With origin configured, a committed batch with a `base` ref counts as
unpublished even when the tracking ref is missing. A branch from an older
release can contain multiple unpublished batch commits. Finish on any
committed batch checks them all against one fetched tip and publishes them
together.
Review every reported overlap before running the printed rebase command.
If a second legacy batch is still open, use `finish RUN --no-push` to include
its changes in the next publication.

`finish` also refuses pending work, interrupted archives, staged changes, and
files outside the batch. Lint errors in changed articles and newly broken
references in unchanged articles block publication. When the batch touches
`knowledge/`, finish lists warnings in changed articles and preexisting
reference errors and summarizes the remaining findings in unchanged
articles. Source-only changes run V5 and reference checks for vanished paths.
Moves from an open question path to its resolved path are allowed. Run
`kb lint --verbose` to see article lint details.

## Repeat until the queue is empty

One batch is bounded by `--max-bytes`, so it may not hold every pending
observation. After `finish` succeeds, run `kb curate start --max-bytes 65536`
again and repeat the process and finish steps for the new batch. Continue
until one of these conditions ends the run:

- `start` prints `No pending observations.` The queue is empty.
- Every observation in a new batch was already deferred earlier in this run,
  and none can now be settled. Defer them again, finish the batch, and report
  the deferred filenames and reasons to the user.

Deferred observations stay in `observations/pending/`, so later batches select
them again.

The `start` report lists each observation larger than the budget under
`Larger than budget` with an exact command that selects it alone, such as
`kb curate start --max-bytes 70000 FILENAME`. When `start` prints
`No observations fit --max-bytes N.`, only such observations remain. Run the
printed command for each one in turn, processing and finishing each batch.

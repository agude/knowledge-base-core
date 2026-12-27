---
name: curate
description: Process pending knowledge-base observations into checked articles, settle each batch item, and publish the result.
---

# Curate the knowledge base

The user starts a curation run. Use this skill only when the user asks you to
curate. Curation edits articles in the content repository and publishes each
batch in one commit. A run continues through successive batches until the
pending queue is empty; see "Repeat until the queue is empty".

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
before it creates the batch. For explicitly requested offline work, use
`kb curate start --no-sync --max-bytes N`; this creates a local batch that is
not synchronized.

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
copy secrets into articles.

Record durable decisions, constraints, discoveries, and outcomes. Omit
temporary working state such as uncommitted changes, push status, passing
tests, intermediate implementation progress, and the agent's remaining tasks.

Retain ongoing project state when it affects a future decision or action.
State what remains true, give an `as of` date, and replace superseded state
when new evidence arrives.

A decision can be durable before implementation is complete. Record the
decision and its rationale independently of the branch carrying the
implementation.

| Fact | Treatment |
|---|---|
| The migration branch has three unpushed commits. | Omit |
| The migration is blocked by an unsupported hardware driver. | Retain until resolved |
| The implementation passed 2,498 tests before merge. | Omit unless historically significant |
| The project abandoned automatic link rewriting because its maintenance cost exceeded the benefit. | Retain |
| The NAS mirror requires a separate push after a release. | Retain as an operational rule |

Before writing or changing a current-state claim, search `kb evidence` for
the subject and inspect relevant later observations, including observations
outside the current batch. Write the most current supported state. Do not
knowingly write an intermediate state that later evidence has superseded.
Cite a later pending observation by its archived path, as below.

Settle only the observations selected for this batch. When a later batch
reaches an observation whose facts are already recorded, verify them. With
extraction, record them as `support`, add any new facts, and complete it as
extracted. Without extraction, complete it as a duplicate, or incorporate
any additional facts normally.

### Extract before choosing the owner

Identify each claim that matters to a future decision. Split claims that
can change independently. Preserve conditions, actor, effective date and
rationale. Distinguish observed results and user decisions from inferences.
An assistant suggestion does not establish a preference. Leave one-off
lookups, debugging steps and routine Git status in the archive. Preserve a
dependency if it affects a decision, such as avoiding data loss during a
migration. Never discard evidence because of a curation judgment.

Before adding a claim to the wiki, identify a future personal decision,
recurring use, responsibility or explicit request to remember it. A true,
lasting answer to a one-off lookup stays searchable in the archive. An
agent recording the answer separately adds no evidence of personal need.

Keep personal context, equipment, domain judgments and relationships
between systems in the wiki. Route conventions, bugs, tests and engineering
decisions to the owning repository, reusable procedures to shared skills
and original records to Johnny.Decimal. Verify the receiving copy before
removing useful wiki prose. Do not edit other projects during curation.
Keep evidence private. Never export personal details, quotations or paths
from the archive.

Check later evidence and open deliveries. Use the dispute procedure for
conflicting claims. A newer message alone does not prove a correction.
Rewrite current prose and cite original observations directly. Review
each claim against its finished section.

### Deliver the claims

Use extraction when `kb curate next` lists `kb curate extract`. For new
batches this requires a committed line in the content repository's
`AGENTS.md` that reads exactly

```text
Durable fact extraction is enabled. All writers support schema 4.
```

Only the operator enables extraction after upgrading every host.
Use `kb facts list` for open deliveries.
Search open and archived claims with `kb facts search TERM...`. Use
`kb facts read ID` to check for a correction before citing an older claim.
Edit wiki destinations first. Pass the complete draft to
`kb curate extract RUN FILENAME` on stdin. For example

```json
{"facts":[
  {"claim":"The desk uses two screens.","basis":"observed","target":"wiki",
   "outcome":"incorporated","destination":"knowledge/desk.md#1"},
  {"claim":"An empty subtitle drops the author.","basis":"observed",
   "target":"repo:example.org/team/importer"}
]}
```

Use numbered sections or #top. Leave every non-wiki delivery open by
omitting the outcome. Route it even when the owner may already have it.
The receiving agent checks the destination and settles the delivery.
Use `observed`, `decision`, `user-decision`, `user-report`,
`inference` or `requirement` for the basis. To correct a published claim,
set `supersedes` to its bare ID. Finish closes the old delivery. For an
incorrect open claim with no successor, the curator runs
`kb curate dismiss ID --reason TEXT` outside a batch.
Specify `sources` with archived message locators whenever possible.
Use `{"support":["fact:ID"]}` for repeated evidence. Combine both arrays
for mixed sessions. Inspect `next`, then run
`kb curate complete RUN FILENAME --disposition extracted`. Repeat extract
before completion to replace the draft. An empty object clears it.
After completion and before finish, repeat extract with the full corrected
set of facts or support. This replaces only that member's extraction.
Use ephemeral with a reason when no durable claims remain. Review open
owners at finish. Open deliveries do not hold the batch open.

When `next` omits extraction, use the existing article outcomes below.

For an incorporated fact, write the text and let `kb edit` place it. Do not
splice text into article files by hand. Front matter changes and whole-page
conversions to the page format below are the exceptions: rewrite the file
directly, then run `kb lint` on it. `replace`, `append`, and `insert` read
section text from stdin; `sub` takes its text from `--old` and `--new`:

```sh
kb edit sub ARTICLE#N --old TEXT --new TEXT  # change one passage; also ARTICLE#top
kb edit replace ARTICLE#N    # rewrite a whole section
kb edit append ARTICLE#N     # add paragraphs or bullets at the end of a section
kb edit replace ARTICLE#top  # rewrite the lead between the H1 and the first H2
kb edit insert ARTICLE --after N     # add a new section; --after top for the first H2
kb edit move ARTICLE#N --after M     # reorder or regroup sections
kb edit remove ARTICLE#N
```

Use `sub` for a localized edit: changing one bullet, adding an entry
mid-section, or fixing a sentence. `--old` must occur exactly once in the
section, outside its heading and the footnote definitions, and `sub` refuses
an edit that changes an H1, H2, or H3. To add a footnote with `sub`, put the
reference and its definition in `--new`. Use `replace` for a substantial
rewrite or to change the outline. Several headings in the text split a
section that is too long. `replace` strips valid legacy section
markers from stdin, including markers copied from `kb read`. Each edit prints
the locators it wrote and any section it renumbered.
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

- An inline-code observation locator such as
  `observations/archived/20261014T205754-bd258adc.md#3`, relative to the
  content root. Use the archived path before `kb curate complete` moves the
  file. Lint checks the pending copy until the archived file exists and
  reports citations that use a pending path as errors. Use a section number
  or heading slug when citing a section.
- Plain text `Alex, YYYY-MM-DD` for a fact Alex supplied.

```markdown
The invoice is paid in full as of 2026-10-14.[^invoice-paid]

[^invoice-paid]: `observations/archived/20261014T205754-bd258adc.md#1`
```

Indent continuation lines by four spaces. `kb read` and `kb recall` show
definitions after the sections that cite them. `kb lint` checks article
structure, metadata, local links, wikilinks, and footnotes before
publication. Legacy section markers and front-matter `sources`, `ttl`, and
`verified` produce deprecation warnings.

## Page format

Articles use Quartz Markdown. Front matter holds `title`, optional `aliases`,
and `updated`, which the commit hook stamps.

- Pages live directly in `knowledge/`, with no subdirectories. The file
  name is the page's identity: lowercase words joined by hyphens, specific
  enough to stay unique (`siding-and-paint-2026.md`, not `project.md`).
  Pages not yet migrated remain in area directories until their area is
  migrated.
- Link pages with wikilinks by file name: `[[file-name]]`,
  `[[file-name#Heading]]`, or `[[file-name|label]]`. Inside a table, escape
  the pipe: `[[file-name\|label]]`. Lint reports a wikilink that names no
  page, more than one page, or no heading. Existing Markdown links stay valid;
  convert a page's links to wikilinks when you rewrite it.
- Group pages with hub pages that link to their members, not with
  directories.
- Put a new fact in the section of the page whose subject it is. Create a
  page, split a section out, or merge pages only as the content
  repository's `AGENTS.md` describes under "Sections and pages".
- Mark a disputed fact with a callout and record the dispute with `kb gap`:

  ```markdown
  > [!warning] Disputed
  > The installer quoted 3 coats; the invoice lists 2. See the open question.
  ```

- When a value changes, write the new value where the old one was and add a
  dated `## History` entry with a footnote that holds the old value.
  Superseded durable facts can belong in History. Temporary implementation
  progress does not become history merely because it is old.

To create a page, write the new file in `knowledge/` in the batch, with
front matter, an H1, and `## Related` last, and link it from its hub page;
later edits use `kb edit`. Create pages that others link to before the pages
that link to them: lint rejects a wikilink to a page that does not exist yet. To migrate a page from an area directory, move it
to `knowledge/` under its final name. To rename or delete a page, rename or
delete the file in the batch with plain file operations (`mv`, `rm`), not
`git mv` or `git rm`: finish refuses staged changes. Before you do, find the links with
`grep -rn '\[\[OLD-NAME' knowledge/` and update them, and update open
questions whose `context` names the old path. Lint reports links that no
longer resolve. `kb curate finish` commits new, renamed, and deleted pages
with the batch.

Settle each item with exactly one outcome:

```sh
kb curate complete RUN FILENAME --disposition incorporated LOCATOR...
kb curate complete RUN FILENAME --disposition duplicate LOCATOR...
kb curate complete RUN FILENAME --disposition ephemeral --reason TEXT
kb curate defer RUN FILENAME --reason TEXT
kb curate drop RUN FILENAME --reason TEXT
```

If a recorded destination is wrong, correct it before finishing:

```sh
kb curate amend RUN FILENAME LOCATOR...
```

Use `incorporated` when the durable fact is in an article. It accepts a whole
article or readable section, and refuses an article that the batch has not
changed, so write the fact before completing. Use `duplicate` when the article already records
the same fact; name a numbered section. Both outcomes accept multiple
destinations. Use `ephemeral` when the observation has no durable value; give a
brief, single-line reason. Use `defer` when more research or a later decision
is needed and the input is unchanged. Use `drop` only when another writer
removed or changed the selected input; explain what happened. Defer and drop
reasons and completion destinations are checked for possible secrets.

Resolve an open question with `kb resolve QUESTION --answer TEXT
--destination LOCATOR` when evidence supports an answer, or use `--obsolete`
when the question no longer applies. `kb curate finish` commits question
moves made during the open batch. The resolve output names the run to finish.
Outside an open batch, `kb resolve` commits the move itself and requires any
destination article to exist in HEAD with no uncommitted changes.

## Finish and publish

After every selected item is completed, deferred, or dropped, review open
questions associated with each changed article. Run `kb questions --context
PATH` for its page and relevant area, once per changed article. Resolve
questions answered by the new article content, mark genuinely obsolete
questions obsolete, and leave unanswered questions open.

Then review `status`, run `kb lint` on changed articles, and finish the batch:

```sh
kb curate status RUN
kb curate finish RUN
```

`finish` renumbers a destination whose section moved when its heading is still
unique, and names `kb curate amend` for any other changed destination. It
refuses an incorporated outcome when the commit would not change the
destination article or would not contain it; restore the edit or amend the
destination, then run it again. The
commit message uses heading slugs for section destinations and keeps the
numbered locator when the slug is empty. Repeated slugs receive numeric
suffixes in article order.
`finish` validates the publication set, commits it once, then fetches, rebases,
and pushes. It refuses pending work, interrupted archives, staged changes,
and files outside the batch. Lint errors in changed articles and newly broken
references in unchanged articles block publication. Finish lists warnings in
changed articles and preexisting reference errors. It summarizes the remaining
findings in unchanged articles. If publication fails after the local commit,
resolve the reported cause and run `kb sync` or repeat `kb curate finish RUN`;
the repeat pushes the existing commit without creating another. Use
`--no-push` only when the user requests a local commit or the machine is
offline. A later `kb sync` publishes it.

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

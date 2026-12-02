---
name: knowledge-base
description: Search the user's knowledge base for prior facts and decisions, and record durable facts or unanswered questions with kb.
---

# Knowledge Base

Use this skill when starting a task or when a task needs a fact that may be in
the knowledge base. The knowledge base holds durable facts from past sessions:
systems, domain rules, people, preferences, and decisions. The content policy
is in the repository's `AGENTS.md`.

## Search

Start with a focused query:

```sh
kb recall backup retention
```

`kb recall QUERY...` prints the best curated sections in full, with a locator,
heading, and the article's updated date or the source's sync date. An article
without an updated date shows `updated unknown`.
It may list matching pending observations and open questions under
`Uncurated`. When a curated section matches, it may also
list up to three raw session transcript rows under `From sessions (raw,
unverified, may be superseded)`. Those rows can be superseded by curated
sections, so check the curated sections first. If no curated section matches,
it returns the best observations, transcripts, and questions as evidence. Add
`--no-sessions` to omit the session rows. Read a printed locator directly:

```sh
kb read knowledge/infra/backups.md#2
```

Read a knowledge page by its exact front matter title or alias with
`kb read "The Siding Project"` or `kb read "3gen#open-items"`. Name matching
ignores case and treats runs of whitespace as one space. An existing path
takes precedence. If the name has no exact match, the command lists up to
five similar titles or aliases with their paths and exits with an error.

`kb read` shows a source record's date, origin, and replacement when present.
`kb recall` marks source records that have a replacement.

`kb read` and `kb recall` append cited footnote definitions to each displayed
section. They also show the oldest `as of YYYY-MM-DD` date
in the displayed section when it has one. Use the dates beside individual
facts to judge how old they are and whether they are still current.
An open conflict question adds `Disputed: TITLE` beneath its targeted heading
in `kb read` and matching `kb recall` results. Keep the current best value in
the article while the question records the competing claims.

Use `kb map PATH` to see the articles and section locators in an area.
Use `kb links ARTICLE` to follow local links and backlinks, including links
in footnotes. Before updating a fact, use `kb links ARTICLE --mentions` to
find other knowledge pages that link to the article or name its title or
aliases. Read the reported locators and use the line numbers to find the
references in the files.

Use `kb questions --context PATH` to list open questions about that area and its
descendants. Use `kb evidence QUERY...` when you need supporting observations,
transcript turns, or resolved questions. Evidence rows include a locator, date,
kind, and title or excerpt; `kb read` accepts the locator unchanged. Add
`--kind`, `--since`, or `--until` when a narrower evidence search helps.

Search again when the task reaches a new system, person, domain rule, or past
decision. Load only the sections needed for the task.

## Publish

To build a publishable tree for the NAS site, run `kb export DIR`. It copies
`knowledge/` and `sources/`, adds area indexes and recent changes, renders open
conflicts as warning callouts, and lists them in `disputed.md`. Pass `--root`
for a plain content directory and `--git-dir` for the bare repository that
holds its history. Every export writes `DIR/.kb-export`. Use `--force` to
replace a non-empty directory only when it contains that marker with the
expected content. A page-only conflict target, `#top`, or `#title` places its
callout at the page top: after the H1 when the H1 is the first nonblank body
line, and at the body start otherwise. A heading target places its callout
after that heading. Malformed conflict questions appear in `disputed.md` with
their parse error and are reported on stderr; the export continues. Export
refuses a destination that is itself a symlink. It refuses `DIR` when it equals
home or is an ancestor of home, including `/`, and allows `DIR` inside home.
`recent.md` requires Git 2.29 or later because first-parent history compares
merges with their first parent starting with that version.

## Record a durable fact

Record a fact when the user corrects you or you learn something non-obvious
that a future session needs. First check whether the knowledge base already
holds it. Skip temporary status, task details that will expire, and facts
already recorded. Never include credentials, tokens, or other possible
secrets. `kb observe` checks the title and body and refuses text that may hold
a secret.

```sh
kb observe --title "Backup restore order" --body "Restore the catalog before the media files."
```

`--body -` reads UTF-8 text from standard input. A successful command writes
one observation under `observations/pending/` and commits it. Do not record on
behalf of a subagent; subagents do not record.

## Record a gap

Use `kb gap` when the task needed an answer that the knowledge base does not
hold and you could not find elsewhere. Give the best-known existing area as
context.

```sh
kb gap --title "Where is the backup disk?" \
  --body "The backup disk location is not recorded." \
  --context knowledge/infra
```

The question is committed under `questions/open/`. Use `kb questions
--context PATH` to find it later. `--body -` reads UTF-8 text from standard
input. Do not put possible secrets in a title or body. To record competing
claims, use `--kind conflict`, target a heading slug or numbered section in a
knowledge article, and repeat `--claim TEXT=SOURCE` at least twice. `kb gap`
stores the resolved heading slug and validates against the staged snapshot.
Claim sources can name a record under `sources/`, an archived observation path
(including a matching still-pending copy), or `Alex, YYYY-MM-DD`.
`kb questions --context` uses the same path resolution as `kb gap`; bare
filenames are matched only within `knowledge/` and `sources/`. Target and claim
source paths normalize `.` and `..` within their area.

```sh
kb gap --title "Backup schedule conflict" \
  --body "The sources give different weekly schedules." \
  --context knowledge/infra/backups.md \
  --kind conflict --target knowledge/infra/backups.md#schedule \
  --claim "The backup runs Sunday.=sources/vendor-guide.md#1" \
  --claim "The backup runs Saturday=Alex, 2026-06-15"
```

Use `kb resolve QUESTION --answer TEXT --destination LOCATOR` to answer an open
question, or use `--obsolete` in place of `--destination LOCATOR` when the
question no longer applies. The command moves the question to
`questions/resolved/`. Outside an open curation batch, commit or finish any
new or edited destination article first so `kb resolve` can commit the move.
During an observation batch, the resolve output names the run, and
`kb curate finish` commits the move with the batch. Finish any open page
batch before resolving a question.

## Curation

The user starts curation. Do not start a batch as part of ordinary task work.
When the user asks you to curate pending observations or named pages, follow
the separate `curate` skill.

---
name: knowledge-base
description: Search the user's knowledge base for prior facts and decisions, and record durable facts or unanswered questions with kb.
---

# Knowledge Base

Use this skill when starting a task or when a task needs a fact that may be in
the knowledge base. The knowledge base holds durable facts from past sessions:
systems, domain rules, people, preferences, and decisions. The content policy
is in the repository's `AGENTS.md`.

## Project deliveries

In a project, run `kb facts list --here` if `kb --help` lists `facts`. Inspect relevant
claims with `kb facts read ID`. Check the current project first. Never
copy personal details, archive quotations or private locators into a repo
or issue. Use synthetic examples. A handoff grants no permission to change
another project or file an issue. Check the latest remote and tracker
before an authorized delivery. If a committed file already covers the claim,
use `--outcome duplicate` with the file and commit. For an existing issue,
use `--outcome filed` with its confirmed URL. Leave uncertain outcomes open.

For a skill delivery, cite the named skill's `SKILL.md`. After an
interruption, retry the same settlement with the original receipt.

Only the main agent may settle verified work in its project. Use
`kb facts settle ID --outcome incorporated --destination PATH --commit SHA`
with a repository-relative file and full commit ID. For issues, pass the
URL as `--destination` and omit `--commit`. If curation is active, retry later
using the same receipt. Subagents only list and read.
Leave dismissals and changes of owner to the curator.

## Search

Start with a focused query:

```sh
kb recall backup retention
```

Check whether the curated sections answer the question. If the answer is
missing or incomplete, retry `kb recall` once with a short keyword query.
Use the conversation to identify the subject. Keep distinctive names,
versions, identifiers and technical terms. For example, if the conversation
identifies the backup tool as Restic, try `kb recall restic backup retention`.

Keep useful results from both searches. Read the relevant sections and
verify that they support the answer. A related topic alone is insufficient.
For historical context, search separately with `kb evidence`. Check older
claims against the current curated account before relying on them.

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

`kb read` and `kb recall` append cited footnote definitions to each displayed
section. They also show the oldest `as of YYYY-MM-DD` date
in the displayed section when it has one. Use the dates beside individual
facts to judge how old they are and whether they are still current.

Use `kb map PATH` to see the articles and section locators in an area. Use
`kb questions --context PATH` to list open questions about that area and its
descendants. Use `kb evidence QUERY...` when you need supporting observations,
transcript turns, or resolved questions. Evidence rows include a locator, date,
kind, and title or excerpt; `kb read` accepts the locator unchanged. Add
`--kind`, `--since`, or `--until` when a narrower evidence search helps.

Search again when the task reaches a new system, person, domain rule, or past
decision. Load only the sections needed for the task.

## Record a durable fact

Keep one-off queries, their answers and routine Git state in the archive.
A lasting answer alone does not justify an observation. Look for recurring
use, a personal decision or responsibility, or a request to remember it.
Project rules and implementation requirements belong with their owners.
Record personal context and cross-system decisions separately.

Record a fact when the user corrects you or you learn something non-obvious
that a future session needs. First check whether the knowledge base already
holds it, and skip facts already recorded.

Record durable decisions, constraints, discoveries, and outcomes. Omit
temporary working state such as uncommitted changes, push status, passing
tests, intermediate implementation progress, and the agent's remaining tasks.

Retain ongoing project state when it affects a future decision or action.
State what remains true and give an `as of` date. When that state changes or
ends, record a new observation that names the one it supersedes; curation
updates the article.

A decision can be durable before implementation is complete. Record the
decision and its rationale independently of the branch carrying the
implementation.

| Fact | Treatment |
|---|---|
| The migration branch has three unpushed commits. | Omit |
| The migration is blocked by an unsupported hardware driver. | Retain; record the resolution when it comes |
| The implementation passed 2,498 tests before merge. | Omit unless historically significant |
| The project abandoned automatic link rewriting because its maintenance cost exceeded the benefit. | Retain |
| The NAS mirror requires a separate push after a release. | Retain as an operational rule |

Never include credentials, tokens, or other possible
secrets. `kb observe` checks the title and body and refuses text that may hold
a secret.

```sh
kb observe --title "Backup restore order" --body "Restore the catalog before the media files."
```

`--body -` reads UTF-8 text from standard input. A successful command writes
one observation under `observations/pending/` and commits it. Do not record on
behalf of a subagent; subagents do not record.

A recorded observation is immutable. Do not edit, rename, or delete a file
under `observations/` with `sed`, an editor, or any other tool. To correct an
observation, record a new one that states the correct fact and names the
filename of the observation it corrects; curation reconciles the two. An
uncommitted change in the content repository stops `kb sync` from pulling or
pushing until someone commits or discards it.

## Record a gap

Use `kb gap` when the task needed an answer that the knowledge base does not
hold and you could not find elsewhere. Give the page the question is about as
context, such as `knowledge/front-door.md`; it may not exist yet. Pages not
yet migrated to the flat layout live in area directories such as
`knowledge/infra`, which also work as context.

```sh
kb gap --title "Where is the backup disk?" \
  --body "The backup disk location is not recorded." \
  --context knowledge/infra
```

The question is committed under `questions/open/`. Use `kb questions
--context PATH` to find it later. `--body -` reads UTF-8 text from standard
input. Do not put possible secrets in a title or body.

Use `kb resolve QUESTION --answer TEXT --destination LOCATOR` to answer an open
question, or use `--obsolete` in place of `--destination LOCATOR` when the
question no longer applies. The command moves the question to
`questions/resolved/`. Outside an open curation batch, commit or finish any
new or edited destination article first so `kb resolve` can commit the move.
During an open batch, the resolve output names the run, and
`kb curate finish` commits the move with the batch.

## Curation

The user starts curation. Do not start a batch as part of ordinary task work.
When the user asks you to curate pending observations, follow the separate
`curate` skill.

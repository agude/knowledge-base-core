---
name: knowledge-base
description: Read the knowledge base and record durable facts, questions, and proposals.
---

# Knowledge base

Use this skill to read the KB or record facts, observations, gaps, and proposals.
Use the separate `curate` skill to write knowledge pages.

## Page model

The KB is a wiki for Alex and agents. Give each project, system or device,
person, organization, place, or recurring topic its own page when two or more
pages reference it or when it has changing state. Otherwise, keep it in a
section of its parent page. Summarize an entity in one sentence of context and
a link to its page. Give each mutable fact exactly one home.

Write `as of YYYY-MM-DD` beside facts that change; readers judge their age from
the date. Do not record counts or other facts that decay silently.

## Read

Start with a focused `kb recall` query. Read matching curated sections before
using uncurated observations, transcripts, or questions as evidence. `kb read`
accepts a path, locator, exact page title, or alias. Title and alias matching
ignores case and repeated whitespace; an existing path takes precedence. If
there is no exact name match, `kb read` lists up to five similar names.

`kb read` and `kb recall` show cited footnote definitions and the dates on
facts in the displayed text. An open conflict appears as `Disputed: TITLE`
under its target. Keep the current best value on the page; the question holds
the competing claims.

Use `kb links` to follow links and backlinks. Add `--mentions` to find pages
that name the target's title or aliases. Use `kb questions` to find open
questions in an area and `kb evidence` to search observations, transcripts,
and resolved questions. Read a returned locator unchanged.

## Record facts, gaps, and proposals

Record durable facts that are not already in the KB with `kb observe`. Do not
record secrets, temporary task details, or facts already present.

Before recording a gap, answer it from public sources or the machine when
possible. Record only what requires Alex or an unreachable source, and name
which person or source is needed. Do not record values that change on their
own, such as balances, pay, or prices.

Facts belong in the KB. Instructions for agents belong in a skill or the
`AGENTS.md` that governs the relevant directory. A proposed instruction is a
question with `kind: proposal` and a target path. Until kb propose is available
in a later release, record the proposal as a gap titled `Proposal: ...`; put the
intended target path and instruction in its body.

Use a conflict question when new evidence disagrees with a page. Keep the
current best value on the page and record both claims against the affected
heading.

## Commands

- `kb recall QUERY...` — find curated sections that answer a query.
- `kb read LOCATOR...` — read a section, page, title, or alias.
- `kb map [PATH]` — list pages and section locators in an area.
- `kb links ARTICLE [--mentions]` — list page links, backlinks, and optional name mentions.
- `kb questions [--context PATH] [--all] [--limit N]` — list open questions, optionally including resolved ones.
- `kb evidence QUERY... [--kind KIND] [--since DATE] [--until DATE] [--limit N]` — search observations, transcripts, and questions.
- `kb observe --title TITLE --body TEXT` — record and commit one observation.
- `kb gap --title TITLE --body TEXT --context PATH` — record and commit an open question.
- `kb gap --title TITLE --body TEXT --context PATH --kind conflict --target ARTICLE#SLUG --claim TEXT=SOURCE --claim TEXT=SOURCE` — record competing claims against a heading.
- `kb resolve QUESTION --answer TEXT [--destination LOCATOR | --obsolete]` — answer or close an open question.
- `kb export DIR [--git-dir BARE] [--root CONTENT] [--force]` — build a publishable Markdown tree.

For page structure, citations, and page-writing commands, follow the `curate`
skill.

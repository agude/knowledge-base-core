# knowledge-base

`kb` lets LLM agent sessions read and search a knowledge base: curated
articles and source documents, and the observations and questions behind them.
`recall`, `read`, `map`, `links`, `questions`, and `evidence` are read-only. `kb observe`
records an observation, `kb gap` records an open question, `kb propose` queues
an external change proposal, and `kb sync` can
record finished Claude Code, Codex, and Goose transcripts. `kb lint`,
`kb new`, `kb edit`, `kb mv`, `kb rm`, and `kb resolve` provide curator checks and explicit
updates.
`kb curate` runs resumable batches for pending observations or selected pages.
`finish` validates a batch, commits it once, and pushes it. The content
pre-commit hook, `kb hook pre-commit`, checks every content commit. `kb setup`
configures a machine and installs that hook, and `kb doctor` names each problem
with its fix. `kb export` builds a publishable tree from `knowledge/` and
`sources/`.

`contrib/site/` contains the Quartz and nginx deployment for publishing that
tree on a Synology NAS. See [contrib/site/README.md](contrib/site/README.md) for
installation and rebuild instructions.

## Usage

```sh
kb recall QUERY...    # find the curated sections that answer a query
kb read LOCATOR...    # read by path, locator, front matter title, or alias
kb map [PATH] [--depth 1|2|3]  # list the articles under PATH, with their sections
kb links ARTICLE [--mentions]  # show links from and to an article
kb export DIR [--git-dir BARE] [--root CONTENT] [--commit SHA] [--force]
kb questions [--context PATH] [--kind gap|conflict|proposal] [--all] [--limit N]
kb evidence QUERY... [--kind KIND] [--since DATE] [--until DATE] [--limit N]
kb lint [PATH...] [--strict] [--verbose]  # check articles before publication
kb lint --records-since SHA --git-dir BARE [--until SHA]  # check V5 across a Git range
kb lint --stale [N]           # list the oldest dates in Status and Open items
kb new PATH --template NAME --title TITLE [--alias A]...
kb edit {replace,append,insert,move,remove,supersede,meta,extract,merge} ...
kb record {add,supersede} ...
kb mv OLD NEW [--title NEW_TITLE]
kb rm PATH
kb resolve QUESTION [--answer TEXT --destination LOCATOR | --answer TEXT --obsolete]
kb resolve QUESTION [--applied TEXT | --answer TEXT --obsolete | --obsolete]  # for proposals
kb curate {start,status,next,complete,amend,defer,drop,abandon,finish,rebase,triage} ...
kb observe --title TITLE --body TEXT  # record an observation and commit it
kb gap --title TITLE --body TEXT --context PATH \
  [--kind conflict --target ARTICLE[#SLUG] --claim TEXT=SOURCE ...]
kb propose --title TITLE --target PATH --body TEXT
kb sync [--status | --no-push | --dry-run]  # harvest transcripts and sync content
kb --help             # every command
```

### Wiki pages

The KB is a wiki for Alex and agents. Give a project, system or device,
person, organization, place, or recurring topic its own page when two or more
pages reference it or when it has changing state; otherwise keep it in a
section of its parent page. Summarize an entity in one sentence of context and
a link to its page. Give each mutable fact exactly one home. Write
`as of YYYY-MM-DD` beside facts that change; do not record counts or other
facts that decay silently.

Locators look like `knowledge/infra/nas.md#2` (an H2 section), `#1.1` (an H3
section), `#top` (the prose before the first H2), `#title`, or a bare path. Every
locator that `recall` and `map` print is accepted by `read` unchanged.
For pages under `knowledge/`, `kb read` also accepts an exact front matter
title or alias, such as `kb read "3gen"` or `kb read "The Siding Project#1"`.
Knowledge page fragments can use heading anchors, such as `#open-items`.
Name matching ignores case and treats runs of whitespace as one space.
An existing path takes precedence. If there is no exact match, `read` exits
with an error and lists up to five similar titles or aliases with their paths.
Curated headers in `kb read` and `kb recall` show an article's `updated`
date. Source record headers show the `synced` date, date of the source,
origin, and replacement when present.
An article without an `updated` date shows a header such as
`knowledge/infra/nas.md#2 | Power loss | updated unknown`.
When the displayed text contains dated facts, the header also shows the
oldest `as of YYYY-MM-DD` date. Use the date beside each fact to judge
whether it is still current.

The content repository comes from the `KB_CONTENT` environment variable, or
from `content = "PATH"` in `config.toml`. That file is
`$XDG_CONFIG_HOME/kb/config.toml`, or `~/.config/kb/config.toml` without
`XDG_CONFIG_HOME`, and `%LOCALAPPDATA%\kb\config.toml` on Windows.

### `kb recall` matching

`kb recall` ranks curated sections by BM25. A curated result can include
matching pending observations and open questions under `Uncurated (pending,
not yet verified)`. Curated results never scan archived observations or
resolved questions. When there is no curated result, recall searches all
observations and questions and shows the best matches as evidence. Each row
shows its locator, date, kind, and title or excerpt. An addressable harvested
message uses `PATH#N`; older transcripts without addressable messages keep a
file locator.

After the Uncurated block, a curated result also prints up to three matching
session transcript rows, from pending and archived transcripts, under `From
sessions (raw, unverified, may be superseded):`. Each row shows its locator,
date, and an excerpt of at most 86 characters: the 80-character excerpt width
plus two ellipses. A transcript that already appears under Uncurated is left
out. The block is omitted when no session row matches, and when no curated
section matches, because the evidence list already holds the sessions.
`--no-sessions` omits the block. Curated sections are the same with or without
it.

Open conflict questions target a page title or heading in a knowledge article.
`kb read` and `kb recall` show `Disputed: TITLE` with the targeted text while
the question remains open. Keep the article's current best value in its prose.

`--in PATH` scopes curated files and observations by their content paths. If
the scope is under `knowledge/` or `sources/`, questions are selected by
context instead: a question matches when its context is the same area, an
ancestor, or a descendant. Other scopes filter questions by their storage
paths. Observation scope continues to use storage paths, so `--in
knowledge/infra` can include a question about that area but excludes stored
observations. Evidence files excluded by storage path are not read; questions
selected by context must be read to inspect that field.

Query words and curated section words are matched the same way:

- Words are lowercased, and English stopwords are dropped.
- Dates, paths, flags, and negation words such as `not` are kept.
- Other words are Porter-stemmed, so `backups` matches `backup`.
- A derived noun maps to its base verb before stemming, so `retention` matches
  `retained`. The table is in `src/kb/derivations.py`.
- A flag such as `--rename` is indexed under the whole flag and under its bare
  word, so a query for `rename` finds it.
- A numeric identifier such as `50-59` or `192.168.1.10` is matched whole, and
  its parts also match. A query for `50-59` finds only sections that contain
  that identifier, and a query for `50 59` finds sections that contain the parts.

### `kb links`

`kb links knowledge/infra/nas.md` lists local Markdown links from the article
and backlinks from pages under `knowledge/`. Backlinks include links to the
article and its sections. Links in footnote definitions appear with the
article locator and the definition's line number. Other links show the
section locator and source line, followed by the target path and any anchor.
The command scans the current files each time.

Add `--mentions` to find lines in other knowledge pages that contain the
article's title or an alias. The search matches whole words without regard
to case and skips code. Each row shows a locator, a one-based line number,
and the matching line's text. Pass the locator before the line number to
`kb read`.

### `kb questions`

`kb questions` lists open questions by default. `--all` includes resolved
gaps and conflicts, and `--limit N` selects how many rows to print (default
20). `--kind gap` and `--kind conflict` select those question kinds;
`--kind proposal` lists the open proposal queue. The header reports the total
number of matches before the limit. Gap and conflict rows show the question
locator, creation date, status, stored context, and title; use `kb read
LOCATOR` to inspect the question body.

Proposals are omitted from normal and `--all` listings. When open proposals
exist, the default and unscoped `--all` listings end with
`N proposals queued (kb questions --kind proposal)`. A `--context` listing
does not show the queue count. Proposal listings group by target in lexical
order. Within each target, questions sort newest first, then by
content-relative path. `--context` filters gaps and conflicts only; it does
not include proposals, even with `--kind proposal`.

`--context PATH` selects questions whose context is that area or one of its
descendants. A shorthand such as `infra` is read as `knowledge/infra`. Contexts
may name an area that does not exist yet, including a deleted article. Deleted
paths remain visible and filterable as stored; the command does not infer a
moved article's new location. Missing or unsafe stored contexts display as `-`
and appear only in an unfiltered listing. Existing question files are not
rewritten. Rows sort by creation date, newest first, then by content-relative
path; invalid or missing dates sort last.

Context resolution matches `kb gap`: content-relative paths are tried before
knowledge-relative paths, and a bare filename is matched only within
`knowledge/` and `sources/`. An explicit existing path outside those areas is
refused.

```sh
kb questions
kb questions --context infra --limit 10
kb questions --context knowledge/projects/shapez2/routing.md --all
```

### `kb evidence`

`kb evidence` searches pending and archived observations, transcripts, and
open and resolved gaps and conflicts, even when curated knowledge matches.
Proposals stay in their explicit queue and do not appear in `kb evidence` or
`kb recall`; use `kb questions --kind proposal` to review them. Kinds are
`observation`, `transcript`, `open-question`, and `resolved-question`;
`--kind` restricts the search to one. Date bounds use strict `YYYY-MM-DD`
values and include both endpoints. Files use the valid date portion of
`created`. Addressable harvested messages use the message timestamp's UTC
date. Records with unknown dates are excluded when a date bound is present.

Kind and date filters are applied before ranking, so they change BM25 corpus
statistics and can change result order. No order is promised to stay the same
across different filters. Results are limited to five by default; `--limit N`
accepts any positive count. Each result is a file locator or, for a qualifying
addressable transcript message, `PATH#N`. `kb read` accepts the printed locator
unchanged. Legacy transcripts that lack addressable message metadata keep file
locators.

```sh
kb evidence "backup disk"
kb evidence --kind transcript --since 2026-10-01 --until 2026-10-31 "session transcript"
```

### `kb gap`

`kb gap` records an attributed question in
`questions/open/<YYYYmmddTHHMMSS>-<8 hex digits>.md` and commits only that
file with subject `Ask: TITLE`. The commit exists before the command reports
success. Other staged files stay staged, and unstaged files remain untouched.
The question stores `title`, `context`, `source: session`, `project`, `host`,
and `created` fields in that order. Questions without `kind` remain gaps; a
conflict adds `kind: conflict`, `target`, and `claims` fields.

All three options are required. Title and body follow the same rules as
`kb observe`; `--body -` reads UTF-8 text from standard input, drops a leading
byte-order mark, and stores CRLF line endings as LF. `--context` is the
best-known area that lacks knowledge. Bare names resolve under `knowledge/`;
content-relative paths and unique filenames are accepted under `knowledge/` or
`sources/`. Context files must exist, and subdirectories must contain a
Markdown file. The `knowledge/` and `sources/` area roots are valid even when
empty. Paths use `/` separators, and the writer rejects blank, absolute or
drive-letter, traversal, fragmented, or control-character contexts.

Use `--kind conflict` with `--target ARTICLE[#SLUG]` and at least two
`--claim TEXT=SOURCE` options to record competing claims. Use the article path
alone for a page-title conflict, for example `knowledge/infra/backups.md`.
Append a heading slug or a numbered section locator such as `#1.1` for a
heading conflict. `kb gap` stores the resolved heading slug. The target must
name a Markdown article under `knowledge/` in the staged snapshot. Claim
sources can name a Markdown record under `sources/`, an archived observation
path, or `Alex, YYYY-MM-DD`. An archived path also resolves through a matching pending
observation. Optional fragments must resolve within source records and
observations. Target and claim source paths normalize `.` and `..` within their
area; a path that climbs above its area is refused with a field-specific error.
For example:

```sh
kb gap --title "Backup schedule conflict" \
  --body "The sources give different weekly schedules." \
  --context knowledge/infra/backups.md \
  --kind conflict --target knowledge/infra/backups.md#schedule \
  --claim "The backup runs Sunday.=sources/vendor-guide.md#1" \
  --claim "The backup runs Saturday=Alex, 2026-06-15"
```

The conflict appears as `Disputed: Backup schedule conflict` beneath the
`Schedule` heading in `kb read` and matching `kb recall` results. Resolve it
with the existing `kb resolve` command when evidence settles the value.

Before writing, `kb gap` checks the title, body, context, and, for conflicts,
the target and every claim for possible secrets. A refusal identifies the
detector and field (or body line) without printing the secret; there is no
override. The generated project, host, timestamp, and random ID fields are not
scanned. Locking uses the shared
`KB_LOCK_WAIT` policy documented for `kb observe`.

If the command is hard-terminated after publishing but before its commit,
inspect the content repository's `git status` before retrying. Deliberately
retain and commit, or remove, the uncommitted question first. The command does
not deduplicate retries. A handled staging or commit failure removes only the
new question and its staging, including edits made by a rejecting hook. If Git
prevents rollback, the command reports the failure and retains the question.
Inspect both its staged and working-tree contents before deciding to commit or
remove it, then retry.

```sh
kb gap --title "Where is the backup disk?" \
  --body "The backup disk location is not recorded." \
  --context knowledge/infra
kb questions --context infra
kb evidence --kind open-question "backup disk location"
kb read questions/open/20261027T120000-0123abcd.md  # use the file printed by kb gap
```

On success stdout is `Wrote: questions/open/<file>` and the exit status is 0.
Usage errors print the usage line. Other failures print nothing to stdout, use
the `gap:` prefix on stderr, and exit 1.

### `kb propose`

`kb propose` records a queued change proposal as a question with `kind:
proposal` and `target`, then commits only that file with subject
`Propose: TITLE`. Use it when an agent recommends a change to a skill,
`AGENTS.md`, or another repository file outside the content repository. Record
facts in the KB with `observe` or `gap`; proposals are for changes that need
Alex's review.

```sh
kb propose --title "Add the repository review rule" \
  --target "~/Projects/example:AGENTS.md" \
  --body "Require a focused review before changing generated files."
kb propose --title "Update a shared skill" --target /srv/skills/example.md --body -
kb questions --kind proposal
```

`--target` accepts a POSIX or Windows absolute path, a `~/`-relative path, or
`REPO:PATH`. Use `REPO:PATH` to keep the target relative to its repository
root; `REPO` is an absolute or `~/`-relative root and `PATH` is relative to
it. The target need not exist on the current host. The stored target keeps
its original spelling, including `~`. A literal colon in `REPO` is not
supported, except for the colon in a Windows drive prefix such as `C:\`.
Targets cannot contain `..` components or control characters and cannot
resolve inside the content repository's `knowledge/`, `sources/`,
`observations/`, or `questions/` areas. The content repository's root
`AGENTS.md` is allowed. `--body -` reads UTF-8 text from standard input.

The default `kb questions` listing reports the queue count without showing
proposal details. `kb questions --kind proposal` groups questions by target.
Proposals do not appear in `--context`, `kb recall`, or `kb evidence`, and do
not add `Disputed` annotations. Lint validates proposal targets but does not
apply V6 context checks to them.

When Alex starts a proposal review run, review each target group, apply accepted
changes through that target's normal review, and then resolve each proposal:

```sh
kb resolve questions/open/PROPOSAL.md --applied "Added the rule to AGENTS.md."
kb resolve questions/open/REJECTED.md --obsolete
kb resolve questions/open/REJECTED-WITH-REASON.md \
  --answer "The rule duplicates existing guidance." --obsolete
```

`--applied TEXT` records an accepted change. `--obsolete` rejects a proposal
with the default text `Rejected during proposal review.`; add
`--answer TEXT --obsolete` to supply a rejection reason. Both outcomes move
the question to `questions/resolved/` and commit the move outside an open
curation batch.

`kb observe` and `kb gap` use the current UTC time for both `created` and the
filename. Set `KB_NOW` to a timezone-aware ISO timestamp to fix that clock;
offsets are normalized to UTC. An invalid value refuses the command before
publication.

### Curation commands

`kb lint` is read-only and works without locks, Git, or network access.
`kb new`, `kb edit`, `kb mv`, and `kb rm` leave their edits in the worktree. `kb resolve` commits the
question move outside an open curation batch. Writers use the shared lock and wait
according to `KB_LOCK_WAIT`,
which is a non-negative number of seconds and defaults to 30.

#### `kb record add` and `kb record supersede`

```sh
kb curate start --pages knowledge/AREA/page.md --title "Add research record"
kb record add --title "Vendor guide" --date 2026-10-14 --origin "Vendor documentation" \
  --file research.md
kb record supersede sources/2026-10-01-vendor-guide.md sources/2026-10-14-vendor-guide.md
kb curate finish
```

`record add` writes `sources/DATE-slug.md` with `title`, `date`, `origin`, and
today's `synced` date. It trims the title and accepts dates through tomorrow.
The generated slug uses NFC Unicode, collapses runs of hyphens, and fits in
100 UTF-8 bytes. If the path is occupied, the command tries `-2`, `-3`, and
so on. Pass `--slug SLUG` to select an exact, unused slug in the same format.

Omit `--file`, use `--file -`, or pass a bare `-` to read standard input
after the batch check. The file or standard input must be UTF-8 and at most
2 MB (2,000,000 bytes). CRLF is normalized to LF. The command scans the
supplied text before taking the writer lock and reports secret findings in
the body by body line number.

`record supersede OLD NEW` adds `superseded_by: sources/NEW.md` to OLD and
`supersedes: sources/OLD.md` to NEW. Use full paths under `sources/` or
filenames in that directory. NEW must be added in the same batch and have
no `superseded_by` field. OLD must not already have `supersedes` pointing to
NEW. `kb read` shows the record's date, origin, and any replacement in the
header. `kb recall` marks records with a replacement.

Add records to an open observation batch when they belong to that work.
Otherwise, start a page batch for the associated knowledge page. `kb curate
finish` validates and commits the records with the batch.

To fix a record added in your latest commit, first verify that the commit
has never been pushed and that the index has no unrelated changes. Run
`git reset --soft HEAD~1` to move HEAD to the parent while keeping the
commit's changes staged. Edit the record, stage the correction, then run
`git commit -C ORIG_HEAD`, which makes a new commit with the original message.
The content hook checks the correction during that commit.

#### `kb lint`

```sh
kb lint [PATH...] [--strict] [--verbose]
kb lint --stale [N]
kb lint --records-since SHA --git-dir BARE [--until SHA]
```

With no path, `kb lint` checks every Markdown article under `knowledge/`. A
path can name one article or a directory under `knowledge/`; paths outside
that directory are refused. The command reports errors for missing or invalid
front matter, H1 and code-fence problems, missing local Markdown-link targets, and
unresolved fragments. It warns when the front-matter title differs from the H1.
It also warns when an H2 is longer than 50 lines, repeats
another H2, or contains a date. It also warns if `## Related` precedes
another H2 or the article exceeds 300 lines or 15 H2 sections.
External URLs, `mailto:`, and absolute paths
are not checked. A local link that escapes the content repository is an error.
Use heading slugs in links to pages under `knowledge/`, for example
`[Restart order](nas.md#restart-order)`. A numeric fragment is valid if it
matches a heading slug, such as `#2024` for `## 2024`. Numbered section
locators still work for records under `observations/` and `sources/` and
in commands such as `kb read` and `kb edit`. Links in `sources/` and
`questions/resolved/` are exempt from missing-target and missing-anchor checks.
Root-escape and footnote observation checks still apply when validating these files.

V3 warns about pages with no inbound Markdown links from another page under
`knowledge/`. It scans links across the corpus and reports orphans within the
paths selected for lint. Links in footnote definitions count. The check exempts
`knowledge/index.md` and `knowledge/AREA/index.md`. The content hook and
`kb curate finish` report newly orphaned pages and orphaned pages changed in the
publication. They count other orphans in the preexisting warning summary. The
content hook uses the staged snapshot.

V4 reports an error when a selected page shares a front matter title or
alias with another page under `knowledge/`. The check uses the same name
matching as `kb read` and lists the conflicting paths. The content hook
checks names in the staged snapshot.

`updated` must be a valid `YYYY-MM-DD` date. Lint warns once per legacy
`<!-- kb-section: ... -->` marker and once per legacy `sources`, `ttl`,
`verified`, `conflict`, `kind`, `private`, or `recheck` field in front matter.
The retired front-matter `conflict` flag only produces its deprecation warning; it does not add a
`, conflict` suffix to article headers. V6 validates open gap and conflict
question contexts, conflict targets, and claim sources. Proposals skip V6
context checks; lint reports a missing, malformed, or content-repository
target. With PATH, `kb lint` checks only questions whose context or target is
under that path. The content hook validates changed
open questions against the staged snapshot and compares only their matching
HEAD questions; it reads target articles and claim sources on demand. Renaming
a targeted heading in a knowledge article also validates open questions
against the full staged article set. An unclosed marker, malformed opener, or
text after the closing delimiter is a syntax error.
An unfinished lead paragraph from a page template is a lint error and blocks
both the content pre-commit hook and `kb curate finish`.

Write `as of YYYY-MM-DD` in plain text next to facts that change. Lint warns
about date-like text after `as of` that uses another format or gives an invalid
calendar date. It skips fenced and inline code.

Use named Markdown footnotes for Decisions entries, History entries, and
facts with an `as of` date. Write a reference such as `[^3gen-paid]` beside
the claim and put its definition after the last section. Indent continuation
lines by four spaces.

```markdown
The invoice is paid in full as of 2026-10-14.[^3gen-paid]

[^3gen-paid]: [Receipt](../../sources/2026-10-14-3gen-receipt.md);
    observation `observations/archived/20261014T205754-bd258adc.md#3`.
```

A citation can use a Markdown link to a `sources/` record, an inline-code
`observations/archived/` locator relative to the content root, or plain
text `Alex, YYYY-MM-DD` for a fact Alex supplied. Observation locators may
include a numbered section or heading slug. Use the archived path during
curation too. Lint checks the pending copy if the archived file does not
exist yet. Lint reports a pending path as an error and prints the archived
path to use.
Lint reports undefined references, unused or duplicate definitions, and
unresolved observation locators. Place definitions outside blockquotes and
list items. Markdown links inside definitions use the
same checks as links in article prose. `kb read ARTICLE#SECTION` and
`kb recall` print the cited definitions after each displayed section.

V8 checks top-level list items under `## Decisions` and `## History`, including
items in their H3 subsections. Each item must start with a valid `YYYY-MM-DD`
date followed by a nonword, nonhyphen character or the end of the entry. Each
item must cite a footnote; nested items are part of their parent entry, and a
reference anywhere in the item satisfies that citation rule. Each sentence
containing `as of YYYY-MM-DD` must cite a footnote in its Markdown paragraph or
table cell. Fenced and indented code blocks are skipped. Normal lint and the
content hook apply V8 to pages without retired front-matter fields or section
markers, so unmigrated pages continue to pass. `kb lint --strict` applies V8
to every page and promotes deprecation warnings to errors.

`kb lint --stale [N]` lists up to N dates (20 by default) from H2 or H3
sections titled Status or Open items, regardless of capitalization.
Each row shows the locator, heading, and date, oldest first. If a date is
inside two matching sections, the row uses the H3 locator.

With no paths, lint prints every error and counts warnings by kind. Pass
paths, `--verbose`, or `--strict` to print every finding. Detailed findings
use `PATH:LINE: error|warning: MESSAGE`. The totals line has the form
`Lint: 2 errors, 1 warning in 4 file(s)`. A clean run prints
`Lint: 0 errors, 0 warnings in N file(s)`. The command exits 1 when it finds
an error or cannot read its input. Warnings alone exit 0. Deprecation warnings
have a `deprecated:` prefix. With `--strict`, lint reports and counts them as
errors. Usage errors print the usage line.

`kb lint --records-since SHA --git-dir BARE [--until SHA]` checks V5
source-record immutability in every commit after SHA through the selected end
commit (`HEAD` by default). SHA must be a full commit ID and an ancestor of the
end commit. It uses the same rule as publication validation: existing Markdown
records may only gain a valid `superseded_by` field. Findings exit 1; invalid
or unrelated range commits exit 2. This mode reads Git objects directly and
does not need a checked-out content directory.

#### `kb new` and `kb edit meta`

```sh
kb new knowledge/projects/example.md --template project --title "Example project" --alias Example
kb edit meta ARTICLE title "New title"
kb edit meta ARTICLE aliases "First alias" "Second alias"
kb edit meta ARTICLE aliases --add "Another alias"
kb edit meta ARTICLE aliases --remove "First alias"
kb edit meta ARTICLE ttl --unset
```

Both commands require an open curation batch and write to its worktree.
`kb new` requires an unused Markdown path under `knowledge/`. The `page`
template includes a lead placeholder and Related. The `project` template
also includes Status, Open items, Decisions, and History. Replace the lead
with `kb edit replace ARTICLE#top`. `kb new` prints a reminder to replace the
lead. Lint treats the placeholder as an error. The content hook stamps `updated`
at commit time.

Titles and aliases must be unique across pages, ignoring case and runs of
whitespace. Each alias is one shell argument. Pass a list to replace the
aliases, or use `--add` or `--remove` to change one alias. `--unset` removes
the deprecated `ttl`, `verified`, `sources`, `conflict`, `kind`, `private`, or
`recheck` field. A title edit updates the H1 if it matches the old title and
rewrites links and conflict targets whose heading anchors change. If the H1
differs or is missing, the command prints a note and changes only the front matter.

#### `kb mv` and `kb rm`

```sh
kb curate start --pages knowledge/user/finances.md
kb mv knowledge/user/finances.md knowledge/money/finances.md --title "Household finances"
kb lint knowledge/money/finances.md
kb curate finish
```

Both commands require a page batch and use content-relative Markdown paths
under `knowledge/`. Include the page you intend to move or remove in
`start --pages`. The destination of a move must be unused.

`kb mv` updates incoming Markdown links in `knowledge/` and open question bodies,
relative links in the moved page, matching open question contexts, and conflict
targets that point into the moved page. A title change also rewrites links and
conflict targets whose heading anchors change. The command preserves query
strings and includes the affected files in the batch.
`--title` changes the front-matter title, adds the old title as an alias, and
updates the H1 when it matches the old title. The command reports a distinct H1.

`kb rm PATH` ignores self-links and lists other knowledge pages linking to
the target, open questions whose context resolves to it, and conflicts that
target it. Before retrying, remove or redirect those links, change the contexts
or targets, or resolve the questions.
Links in `sources/` and `questions/resolved/` are exempt from the deletion check.

#### `kb edit extract` and `kb edit merge`

```sh
kb edit extract ARTICLE#SECTION --to PATH [--title T] [--summary TEXT]
kb edit merge FROM INTO [--under HEADING]
```

Start a page batch with `kb curate start --pages PATH...`. Include the
existing source page for extract, or both pages for merge. The commands add
rewritten knowledge pages to the batch. Extract and merge add open questions
whose contexts, conflict targets, or body links they update. Run `kb lint` and
`kb curate finish` to validate and commit the result.

Before extracting or merging, convert legacy `sources` in front matter or
section markers that supply provenance for the moved content to footnotes.

Extract takes a section number, heading, or heading slug. It creates an
unused Markdown path under `knowledge/` from the `page` template and moves
the section's prose into the lead. Its subsections keep their nesting under the
new H1, and its cited footnotes move with the content. The original heading
stays with a summary and a link to the new page.
`--title` defaults to the section heading. Omitting `--summary` leaves a one-line
placeholder and prints a reminder to replace it. Lint treats the placeholder as
an error, so the content hook and `kb curate finish` block publication until it
is replaced. Links to the extracted heading go to the new page. Links from
within the extracted content to that heading use the new page's H1 anchor.
Reference-style links in the moved prose and footnotes become inline links.
Extract lists open questions whose context is the source page for the curator
to review and rewrites conflict targets for headings moved to the extracted
page. Merge rewrites conflict targets for headings moved into the retained page.

Merge moves FROM's lead and sections into INTO and removes FROM. Sections
go before INTO's final Related section if present. Use `--under HEADING`
to nest the content under an existing section. When FROM's H1 becomes the
heading of its lead, its sections nest under that heading and whole-page links
to FROM point to that anchor. Merge refuses nesting below H6. FROM's title and
aliases become aliases on INTO. Open question contexts point to INTO. Links to
surviving headings use their new anchors. Conflict targets for moved headings
also point to their new anchors. Missing anchors stay in the
links for lint to check. Footnotes with colliding labels get distinct labels
and retain their citations.

#### `kb edit`

```sh
kb edit replace LOCATOR < SECTIONS
kb edit append LOCATOR < PARAGRAPHS
kb edit insert ARTICLE --after FRAGMENT < SECTIONS
kb edit insert ARTICLE --before FRAGMENT < SECTIONS
kb edit move LOCATOR --after FRAGMENT
kb edit move LOCATOR --before FRAGMENT
kb edit remove LOCATOR
kb edit supersede ARTICLE#SECTION --text NEW_TEXT --history ENTRY --cite LABEL=TARGET
```

The writer supplies the text; `kb edit` decides where it lands. `LOCATOR` is an
article under `knowledge/` with a numbered section, `ARTICLE#N` (an H2 with its
H3s) or `ARTICLE#N.M` (one H3). `replace` and `append` also take
`ARTICLE#top`, the lead between the H1 and the first H2. `FRAGMENT` is a
section number, or `top` with `--after` for a new first H2.

- `replace` swaps the whole section for the sections on stdin. The text must
  start with a heading of the same level. Several sections split one. Rewrite
  the section and replace it when no old value needs to be kept in History.
  `replace` strips valid legacy section markers from stdin, including markers
  copied from `kb read`.
  With `#top`, the prose on stdin replaces the lead and the H1 stays. The text
  must not contain an H2 or H3.
- `append` adds paragraphs to the end of the section's own text, before any
  H3 it holds, or to the end of the lead with `#top`. The text must not
  contain an H2 or H3.
- `insert` adds sections after or before an anchor. An H2 is placed relative
  to an H2. An H3 goes before or after an H3, or `--after` an H2 as its last
  H3.
- `move` takes a whole section to a new place under the same rules.
- `remove` deletes a whole section.
- `supersede` replaces the section body with `--text` and appends `--history`
  as a dated list entry under `## History`. It creates that heading before
  `## Related` when needed. The command adds `[^LABEL]` to the History entry
  and writes its definition from `TARGET`. Use supersede when a value has
  changed and the old value must remain in History; use `replace` for edits
  that do not preserve a prior value. `ENTRY` starts with a valid `YYYY-MM-DD`
  date followed by a nonword, nonhyphen character or the end of the entry. When
  History already ends in a list, supersede reuses its marker and tight or loose
  spacing; ordered lists continue with the next number and keep their delimiter.
  `NEW_TEXT` is the section body without its heading and must not contain
  H1, H2, or H3 headings. Supersede takes a numbered section, refuses `#top`
  and the `## History` section itself, and refuses headings in `ENTRY` or
  `TARGET`. It reuses an existing `LABEL` only when its definition text is
  identical; a different definition is refused so older citations keep their
  meaning. `TARGET` is a Markdown link to a `sources/` record, an inline-code
  locator under `observations/archived/`, or `Alex, YYYY-MM-DD`. A pending
  observation locator is refused with its archived path.

```sh
kb edit supersede knowledge/projects/solver.md#1 \
  --text - \
  --history "2026-12-01: The solver used algorithm v1." \
  --cite old-solver="Alex, 2026-12-01" <<'EOF'
The solver uses algorithm v2.
EOF
```

`--text -` reads the replacement from stdin. Supersede requires an open
curation batch. Start a page batch with `kb curate start --pages PATH...` when
the edit is not part of an observation batch. The edit stays in the worktree;
`kb curate finish` commits the batch.

Section edits keep footnote definitions at the end of the article and remove
definitions whose last reference an edit removes. Include new definitions
with new references on stdin. To update a definition, supply it with the
existing label. Labels match case-insensitively. The new text applies to
every section that cites the label. You can also include its unchanged
definition when copying a section from `kb read`.

Writer-supplied text is scanned for possible secrets before anything is
written. It must not start with `---`, contain an H1, or leave a code fence open. CRLF
input is normalized and written with the article's line ending. Outside the
edited prose and footnote definitions, lines keep their bytes. The edited
article is linted in memory, and an edit
that adds a lint error is refused. The file is replaced atomically under the
shared writer lock and left uncommitted.

Success prints `Edited: PATH`, then the locator and heading of each section the
edit wrote, one `Renumbered: PATH#OLD -> #NEW | HEADING` line for each section
whose number changed, and any lint warning the edit added. A missing section
lists the article's sections. Failures use the `edit:` prefix on stderr and
exit 1.

#### `kb resolve`

```sh
kb resolve QUESTION --answer TEXT --destination LOCATOR
kb resolve QUESTION --answer - --destination LOCATOR
kb resolve QUESTION --answer TEXT --obsolete
```

`QUESTION` must resolve to one file under `questions/open/`. For gaps and
conflicts, supply `--answer TEXT` and exactly one of `--destination` and
`--obsolete`. An answered question's destination
must be a locator that `kb read` resolves under `knowledge/`, including a
valid section fragment. The command stores its canonical content-relative
locator. `--obsolete` marks a question that no longer needs an answer and does
not store a destination. `--answer -` reads UTF-8 text from standard input,
drops a leading byte-order mark, and stores CRLF line endings as LF; the answer
must contain non-whitespace text.

For a proposal, use `--applied TEXT` to record an accepted change, or
`--obsolete` to record a rejection. Add `--answer TEXT` with `--obsolete` to
record a specific rejection reason. Without `--answer`, the rejection text is
`Rejected during proposal review.`. `--applied -` reads its text from standard
input.

An answered gap or conflict adds a quoted `destination` field. An applied
proposal sets `resolution: applied`; its application text stays in the
resolution section. The resolved copy keeps the open question's filename
under `questions/resolved/`. It preserves the original text and appends
`resolved` and `resolution` front matter fields, then adds
`## Resolution (YYYY-MM-DD)` and the answer or application note. The command
scans the destination and resolution text for possible secrets. A refusal
names the detector and either `at destination` or `at answer line N`, without
printing the secret.

`kb resolve` refuses a question outside `questions/open/`, an invalid
destination, a proposal outcome used on a gap or conflict, a gap outcome used
on a proposal, or an existing resolved copy. It publishes the resolved file
atomically, then removes the open file. Outside an open batch it commits
only the question paths, under the shared writer lock. It refuses staged
changes to either question path. For an answered question, the destination
article must exist in HEAD and have no uncommitted changes. Commit or finish
the article first. During an open batch, `kb curate finish` includes the move
in the batch commit.

If Git rejects the commit and HEAD is unchanged, `kb resolve` unstages the
question paths, restores the open question, and removes the resolved copy.
If unstaging fails or the commit outcome is uncertain, the command preserves
the files and index for inspection. If the process is hard terminated between
publication and removal, both files remain and another `kb resolve` refuses the
existing resolved copy. Inspect the resolved copy, then remove the duplicate
open file manually before continuing.

Success prints
`Resolved: questions/open/<file> -> questions/resolved/<file>`. During an open
batch, it also prints `Not committed: kb curate finish <run id> will include it.`
Failures print nothing to stdout, use the `resolve:` prefix on stderr, and
exit 1. A usage error prints the usage line.

Example gap-to-resolution flow:

```sh
kb gap --title "Where is the backup disk?" \
  --body "The backup disk location is not recorded." \
  --context knowledge/infra
# Replace this example path with the Wrote path returned above.
kb resolve questions/open/REPLACE_WITH_FILE.md --answer "The disk is stored on the NAS." \
  --destination knowledge/infra/nas.md#1
kb questions --context infra
kb questions --context infra --all
```

#### `kb curate`

An observation batch selects pending observations and records each outcome.
A page batch records a scope of existing pages and allows new pages. Both
store a JSON manifest. The curator edits articles in the working tree, then
`finish` validates and commits the batch once.

```sh
kb curate start --max-bytes 65536 [FILENAME...]
kb curate start --no-sync --max-bytes 65536 [FILENAME...]
kb curate start [--no-sync] --observation ID
kb curate start --stale N
kb curate start --pages knowledge/a.md [PATH...] [--title TEXT]
kb curate status RUN
kb curate next RUN [--query TEXT]
kb curate complete RUN FILENAME --disposition incorporated LOCATOR...
kb curate complete RUN FILENAME --disposition duplicate LOCATOR...
kb curate complete RUN FILENAME --disposition ephemeral --reason TEXT
kb curate defer RUN FILENAME --reason TEXT
kb curate drop RUN FILENAME --reason TEXT
kb curate abandon RUN
kb curate finish [RUN] [--no-push]
kb curate rebase RUN SHA
kb curate triage [--dry-run]
```

`start --pages` opens a local batch from a clean worktree and selects no
observations. It does not synchronize with origin. Supply content-relative
Markdown paths under `knowledge/` and an optional title. Use `kb edit` and
`kb edit meta` on the named pages
or pages added during the batch. Use `kb new` to add a page.
Finish the page batch before resolving questions.
`kb curate finish` selects the open batch when RUN is omitted. For a page
batch, it commits the changes to the named pages, new pages, files updated by
`kb mv`, and the manifest.
If no pages changed, it deletes the local manifest and closes the batch
without a commit or push.
Every start mode refuses while another batch commit is unpublished and names
the required `kb curate finish RUN` command. `kb curate abandon RUN` removes an
uncommitted batch only when the index is clean, every observation member is
still pending, and the manifest is the only dirty worktree path. If any member
has a recorded completion (including an interrupted completion), defer, or
drop decision, settle the remaining members and finish the batch. If
`git rebase --skip` removes a batch commit and its manifest, `kb doctor` points
to `kb curate abandon RUN`. In this stranded-ref case, abandon clears the refs
only when no rebase is in progress, no commit on any branch or stash contains
the manifest, and no linked worktree has the manifest. A missing manifest in
the current worktree does not prove that the batch is gone.
`kb curate drop` always requires `RUN FILENAME --reason TEXT`; it drops one
pending observation and keeps the batch open.
It pushes when `origin` is configured, unless you pass `--no-push`. Page batch
manifests use schema version 4 and record the scope and title. The commit
message lists the scope and changed pages.

`start --stale N` opens a local page batch for the N pages with the oldest
valid `as of` dates in Status and Open items. N must be positive, counts pages
once even when a page has several dates, and takes every dated page when N is
larger than the number available. Page order and date ties match
`kb lint --stale`; `curate next` lists each selected page's section locators
and dates. The mode does not synchronize, and `--no-sync` is a usage error.
Run `kb sync` first to refresh local pages. If no page has a valid date, the
command prints `No dated pages in Status or Open items.` and exits 0 without
creating a batch.

`start --observation ID` opens a normal observation batch with exactly one
pending observation and does not require a byte budget. ID may be the filename,
its stem, or `observations/pending/NAME.md`. This differs from explicit
`FILENAME...` with `--max-bytes`, which selects one or more observations subject
to the supplied budget. The request mode accepts an item larger than the usual
budget. It refuses an archived or unknown ID and a pending transcript selected
by triage; run `kb curate triage` for those transcripts. It synchronizes by
default; pass `--no-sync` for offline work. `--stale`, `--observation`,
`--pages`, and explicit observation filenames are separate start modes.

An observation batch requires a byte budget. It counts the UTF-8 bytes that `next` shows for
each observation, including front matter: the curation view of a session
transcript, or the whole file for anything else. It selects ordinary Markdown
files directly under `observations/pending/`. It snapshots the chosen
filenames, original sizes, hashes, and shown sizes in
`observations/batches/RUN.json`. A clean Git worktree is required
when the batch starts. Automatic selection proceeds by creation date; explicit
filenames preserve their supplied order. If an observation is larger than the
budget, `start` prints a command that selects that file alone with its own
size as the budget.

Before it selects anything, `start` takes the writer lock once and runs the same
recovery and harvest as `kb sync`, when `harvest_since` is set. It then fetches,
rebases onto the checked upstream commit, and pushes local commits. If a batch
commit is unpublished, start refuses and prints
`run: kb curate finish RUN`; it creates no new batch until that batch is
finished. Otherwise it prints `Pulled: N commit(s)`, `Pushed: N commit(s)`, or
`Already in sync.` It creates no batch
when there is no `origin`, HEAD is detached, the fetch fails, the rebase
conflicts (the rebase is aborted and local commits are kept), or the push
fails. The message names the failing step and says `no batch created`. Use
`--no-sync` for offline work. It creates a local batch and prints
`Not synchronized: local batch`. The manifest records `synchronized` and
`base_commit`, the HEAD the batch started from. New observation manifests use
schema version 3 and record each member's `shown_bytes`. Page manifests use
schema version 4. Versions 2, 3, and 4 remain readable. Versions 5 and 6 were
never released and are refused. Version 1 manifests are refused; finish them
with kb 0.4.2 or earlier before upgrading.

Each clone keeps local review state in `refs/kb/curate/RUN/base` and
`refs/kb/curate/RUN/upstream`. Every start mode records the batch's
`base_commit` in `base` and records the tracking commit in `upstream` when
the tracking ref exists. Git updates both refs together when both commits
are available. The manifest stays portable across clones.

The RUN below came from an isolated fixture repository. A real run prints its
own RUN; use that value for every later command.

```text
$ kb curate start --max-bytes 65536
Already in sync.
Created batch: 20261026T120000-8664e45f
Selected: 2 observation(s)
Selected bytes: 456
Eligible pending observations: 2
Input budget: 65536 bytes
Open questions: 1

$ kb curate status 20261026T120000-8664e45f
$ kb curate next 20261026T120000-8664e45f
```

`status` and `next` take no locks and write nothing. `status` reads local Git
refs to report whether the batch is committed and published; it never contacts
`origin`. `next` prints the observation, up to three matching curated
sections, and up to five related gap or conflict questions. The byte budget
limits only the observations; these sections and question rows add to the
context shown for each item. Proposal questions remain in their queue and do
not count as open questions here.

For a session transcript, `next` prints a curation view. The stored file is
unchanged. Each message keeps its text, and the shell blocks of a message and
the command-only messages after it become one stub:

```text
[38 command(s) in messages 120-158, 41 KB: rg x12, sed x9, patch x4, uv x3, git x2, 8 more. Read with: kb read observations/pending/FILE.md#N, N 120-158]
```

A stub counts the commands, gives their size, and names up to five programs by
frequency. For Codex, the programs come from the literal commands in each exec
script; a patch is `patch`, and a script with neither is `js`. `kb read
observations/pending/FILE.md#N` prints message N with its commands in full.
`next` reports both `Input bytes`, the stored size, and `Shown bytes`, the size
of the view. `--query`
replaces the observation title when another query better describes the work.

Use `kb edit` to place article text, then pass its printed locator to
`complete`. After completion, run `kb lint` on changed articles. Resolve
questions with `kb resolve` when evidence supports an answer.

`incorporated` accepts a whole knowledge article or a readable section.
`duplicate` requires a numbered section. Both can name multiple destinations;
the manifest stores each canonical locator and its current heading. `ephemeral`
accepts no destination and requires a single-line reason. Completion adds the
batch identifier, the original file's hash, and an ephemeral reason to the
archived observation. The manifest keeps the disposition, the full destination
list, and the archived file's hash. Use `finish` to stage and commit the batch.
The command scans supplied destinations and ephemeral reasons for possible
secrets before reporting validation errors. Successful completion prints the
pending-to-archived path; failures use the `curate:` prefix and exit 1.

If completion stops after saving its archive intent, repeat the exact
`complete` command printed by `status`. Recovery checks the recorded hashes:

| Files present | Recovery |
|---|---|
| Original pending file only | Rebuild and publish the recorded archive. |
| Original and expected archive | Remove only the unchanged pending copy. |
| Expected archive only | Mark the member complete. |
| Neither copy, changed input, or conflicting archive | Stop and inspect the files manually. |

`amend RUN FILENAME LOCATOR...` replaces the destinations of a completed
incorporated or duplicate member in the batch manifest and prints
`Amended: FILENAME -> LOCATORS`. A committed batch cannot be amended.

`defer` keeps an unchanged pending file for a later batch. `drop` records a
reason when another writer removed or changed that file; it leaves the file as
found. Both scan the reason for possible secrets. Identical retries succeed.
Dropping an unchanged input or deferring a changed or missing input is refused.

`finish RUN` publishes a settled batch. It refuses before it writes anything
when the batch has pending work, an interrupted archive, a detached HEAD, no
`origin` for an observation batch (unless `--no-push`), staged changes already
in the index, or a worktree path outside the batch. The observation batch
publication set contains the following files.

- changes under `knowledge/`, `sources/`, and `questions/`;
- each completed member's new archive and removed pending file;
- each dropped member's removed pending file, when it was deleted;
- the batch manifest.

Anything else is listed, up to eight paths and then a count, and finish
refuses. A pending observation that arrived after `start` is never swept in;
the next batch that selects it handles it.

Finish stages the publication set and validates that snapshot before
committing. If validation fails, finish clears its staging. Changes under
`knowledge/` run full article lint. Changed articles must decode as UTF-8
and pass lint. Errors in changed articles and newly broken references in
unchanged articles block publication. Finish prints relevant warnings and
preexisting reference errors and summarizes other preexisting findings.
Run `kb lint --verbose` for details. Source-only changes run V5 and check
references to removed paths.

Before creating a new finish commit, every completed archive must still match
its recorded hash and have no pending copy. Incorporated and duplicate outcomes
must still name the recorded destination locators and headings. When an edit
renumbered a destination section and its recorded heading is still unique at
that level in the article, finish updates the manifest and prints
`Renumbered destination: FILENAME: OLD -> NEW | HEADING`. Any other changed
destination refuses publication and names the `kb curate amend` command that
corrects it. Missing or changed archives refuse publication without changing
files or staging. A retry after the publication commit already exists publishes that
commit instead of creating another.

Finish stages exactly the publication set, checks the staged paths against it,
and commits once. Before the commit, it compares changed `knowledge/` pages
with pages changed by local commits since the reviewed base and by commits from
the fetched `origin/BRANCH`. The reviewed base is
`refs/kb/curate/RUN/base` when it is an ancestor of HEAD. Otherwise finish
uses the manifest's `base_commit`. Git rename detection checks both old and new paths. A
deletion or rename on either side also blocks when a changed page on the other
side links to the removed path. Finish lists each overlapping page, the full
local review SHA or upstream commit SHA, the commit subject, and a `git diff`
command. For an open batch, a local overlap names `HEAD`; for a committed batch,
it names the batch commit's parent. A missing `base_commit`, unrelated history,
or rewritten upstream history refuses the check instead of skipping it.
Non-overlapping changes still rebase and publish.

If `finish` reports an overlap, review every listed change against the exact
commit it names:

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
changes after `SHA`. It uses the validation and message from `finish --no-push`
to commit an open batch. When the previous upstream shares history with HEAD,
rebase uses that history to select the local commits to replay onto `SHA`.
This preserves unpushed local commits and leaves dropped upstream commits out
of the new branch. A plain `git rebase origin/BRANCH` can replay commits that
an upstream rewrite dropped. A batch without its own usable `upstream` ref
borrows one from an earlier unpublished batch when available. If none is
available, `kb curate rebase` refuses a plain rebase when `HEAD` contains
commits below the batch that `SHA` lacks. Review them with
`git log --oneline SHA..PARENT`. If it shows only your own unpushed commits,
keep them with `kb curate rebase RUN PARENT`. If it shows commits that origin
dropped in a rewrite, run `git rebase --onto SHA PARENT`, then
`kb curate rebase RUN SHA`. If the list mixes both kinds, or the keep path
refuses because upstream also changed a batch page, take the drop path, finish
the batch, then `git cherry-pick` your own commits from the list, oldest
first (the list shows newest first), and run `kb sync`.

If upstream history was rewritten, review the exact SHA printed by finish and
run the printed rebase command. Both commands check the recorded upstream,
the pre-fetch tracking tip, and the tracking reflog for former upstream
commits in local history. This includes upstream commits integrated after
the batch started. When the reflog is unavailable and the refs do not explain
local commits, finish and rebase require an explicit decision to keep or drop
them. An explicit decision to keep local commits is stored in the clone's
`refs/kb/curate/RUN/reviewed` ref.

If the rebase stops before applying the batch commit, `kb curate finish RUN`
reports that a rebase is in progress. When `kb curate rebase` encounters a
stopped `git rebase`, it does not record the reviewed SHA in the refs. Resolve
the files, stage them, and run `git rebase --continue`. Once it completes,
rerun `kb curate rebase RUN SHA`; it runs `git rebase --onto SHA UPSTREAM`
again. That rebase is a no-op when nothing was dropped, and the command then
records the refs. Run `kb curate finish RUN` afterward. An
aborted rebase leaves the previous review in effect. After an automatic
rebase, finish records the checked upstream SHA in both refs before pushing.
A rejected push leaves the rebased commits and review refs in place for the
next finish. Publication releases the refs. Without origin, rebase also
releases the refs.

`--no-push` checks local commits but does not fetch. With origin configured, it
leaves the batch committed locally; finish checks upstream changes when it is
published later. Without origin, `finish --no-push` is publication and there
are no unpublished batches. A failed fetch still checks local commits, then
leaves the publication commit unpublished. `kb sync` records a held outcome and
does not integrate while a batch commit is unpublished; `kb doctor` names that
batch and points to `kb curate finish RUN`. Every `kb curate start` mode refuses
and prints `run: kb curate finish RUN`. Repeat finish after connectivity
returns; it checks upstream changes
before any rebase. Finish fetches before making a new publication commit, so an
overlap leaves an open, uncommitted batch.

With origin configured, a committed batch with a `base` ref counts as
unpublished even when the tracking ref is missing. If an older kb left
multiple unpublished commits on one branch, finish on any committed batch
checks all batches against the same fetched tip and publishes them together.
Review every reported overlap before running the printed rebase command.
If a second legacy batch is still open, use `finish RUN --no-push` to include
its changes in the next publication.

The message lists the counts, each article changed, every
outcome with its locator or reason, and each question resolved. Section
destinations use heading slugs such as `knowledge/home/hvac.md#weekly-timer-behavior`.
Repeated slugs receive numeric suffixes in article order. An empty slug keeps the
numbered locator.
For a chain of moves in a page batch, the commit's page scope lists the original
and final paths.
The commit runs the content hook. If the commit fails before it is created,
finish unstages only the paths it staged and leaves worktree bytes unchanged.
If Git cannot unstage them, finish preserves the files and reports the paths that need
inspection. When an interrupted commit's outcome cannot be established, finish
preserves its files and index and directs you to inspect Git status and HEAD
before retrying. Finish fetches and checks upstream before making the batch
commit, then rebases onto that exact checked commit and pushes. If origin moves
after the check, the push is rejected and `finish` directs the curator to run it
again. A failed fetch checks
local commits, creates the local batch commit, and exits 1 without rebasing;
repeat `kb curate finish RUN` to check upstream before publication. An overlap
refuses before a new commit or rebase. A rebase conflict or a failed push exits
1 with `Committed locally; not published`. Resolve the cause, then repeat
`kb curate finish RUN`; it checks again and resumes the existing commit without
making another curation commit. `--no-push` stops after the commit. With
origin configured, success prints the commit hash and `Published: origin/BRANCH`.
Without origin, `finish --no-push` prints `Published locally; no origin
configured`. A repeated finish after publication prints `Already published`.

`kb curate status` reports the publication state from local refs: unpublished,
committed locally, or published as the commit that holds the manifest.

#### `kb curate triage`

`kb curate triage` archives pending session transcripts that a triage rule
matches, the same rules that harvest applies when it saves a transcript. It is
for transcripts already pending: those saved before triage existed, or by a kb
on another host that does not triage yet.

```sh
kb curate triage --dry-run
kb curate triage
```

- `delegated`: the front matter has `parent_session`. This covers every host's
  transcripts.
- `curation`: this host's transcript of the session shows the user invoked the
  `curate` skill. Every pending part of that session matches. Run the command
  on each host to triage that host's curation runs.

A transcript stays in the queue, with a warning, when a curated document links
to it, or when a transcript that stays names its session in `forked_from`,
because its observation holds that transcript's shared messages. A transcript
stays when it matches no rule, is kept, or was archived by curation, and a kept
transcript protects the session it names in turn. A transcript
that already has a `triage` field also stays: to curate a triaged transcript,
move it back to `observations/pending/`.

The command takes the writer lock, runs the same recovery as `kb sync`,
requires a clean worktree, and refuses while a batch is open. It moves each
match to `observations/archived/` with `triage: RULE` added to its front
matter, commits the moves once as `Triage: N session transcript(s)`, and prints
the count for each rule. The commit is pushed by the next `kb sync` or
`kb curate finish`. If the commit fails, the moves are undone; if the process
stops before the commit, the next `kb sync` or `kb curate triage` restores
them. `--dry-run` lists each match and its rule and changes nothing.

After the counts, the command lists each transcript that matches a rule but
stays in pending, with the reason:

```text
Kept in pending: 1 session transcript(s) that match a rule
  observations/pending/20261031T170000-ace0817a.md (delegated)
    Holds the opening messages of observations/pending/20261031T224501-44e48236.md, which leaves them out and names this session in forked_from. Curation still needs to read them.
```

Kept transcripts are curated like any other pending file. A source transcript
that cannot be read is reported on stderr as `could not read transcript`, and
the command exits 1 after finishing the rest: a curation run in that transcript
cannot be detected, so its parts stay pending.

### Content pre-commit hook

`kb hook pre-commit` is the content repository's Git pre-commit hook. Git may
run it from the repository root; the hook reads the configured content root and
converts Git paths before validating staged articles. `kb setup` installs a
three-line script that calls this command by its absolute path. See
[`kb setup`](#kb-setup).

- Changes under `knowledge/` run full validation. Source-only changes run V5
  and check references to removed paths. Changed open questions validate their
  contexts, conflict targets, and claim sources against the staged snapshot;
  question-only checks load the changed questions and the blobs they name. If
  a knowledge, source, or observation path is removed, the hook also validates
  open questions that cite that path, including archived observation locators
  that relied on a pending copy. Moving a question to its resolved path does
  not trigger a content search.
- New source entries must be regular files. A type change to a symlink is
  rejected for any `sources/` path, including non-Markdown entries such as
  `.gitkeep`. New Markdown records under `sources/` need closed front matter
  with `title`, `date`, `origin`, and `synced`. Use YYYY-MM-DD for both dates.
  A `supersedes` or `superseded_by` value must name another regular Markdown
  record in the staged snapshot. A new record cannot name the same record in
  both fields.
- V5 permits one change to an existing Markdown record. Add a
  `superseded_by` field with a literal, unquoted `sources/*.md` path.
  Changes to body, mode, and other metadata, as well as deletions and
  moves, fail validation.
- An article staged with unstaged worktree changes refuses the commit. Stage or
  discard the other changes first.
- The hook validates the effective Git index, including a temporary index
  for a path-limited commit. `kb curate finish` also validates its staged
  publication set. References must resolve against that snapshot. The hook
  reports errors before stamping article dates.
- A reference error in an unchanged article blocks publication when the
  reference was valid in HEAD and becomes invalid in the proposed snapshot,
  including after section removal or a target rename. References that were
  already invalid are listed individually during full validation. The hook and `kb curate finish`
  summarize the remaining findings in unchanged articles in one line. Run
  `kb lint --verbose` for each finding.
- After validation, `updated` is set to today's UTC date on each staged article
  whose date differs, and the article is staged again. Lint requires an
  existing `updated` field.
- A commit made through a temporary index, as `git commit -- PATH` does, is
  validated but not stamped. The hook reports each article that keeps its older
  value.
- Article symlinks must resolve inside the content root in the selected snapshot.
  Relative Markdown links use the article link's directory as their base, even
  when its target is in another directory. Internal links retain their link text.
  Stamping writes the target only when Git reports no unstaged target changes.
  When the target is also in the
  staged article set, its stamp is staged; otherwise the target's stamp remains
  an unstaged worktree change. Staging a link never stages unrelated target edits.
- The hook takes no writer lock. Commands that already hold the lock can commit
  through it without waiting.

### `kb map` output

`kb map` prints each article as `PATH | Title`, followed by its sections as full
locators that `kb read` accepts. This example is the first two articles of the
output of `KB_CONTENT=tests/fixtures/content uv run kb map --depth 3`:

```text
knowledge/infra/backups.md | Backups
  knowledge/infra/backups.md#1 | Schedule
knowledge/infra/nas.md | NAS
  knowledge/infra/nas.md#1 | Restart order
  knowledge/infra/nas.md#2 | Power loss
```

### `kb export`

```sh
kb export DIR [--git-dir BARE] [--root CONTENT] [--commit SHA] [--force]
```

`kb export` copies `knowledge/` and `sources/` into a publishable tree while
keeping their relative paths. It removes legacy section markers and the
deprecated `ttl`, `verified`, `sources`, `conflict`, `kind`, `private`, and
`recheck` front-matter fields.
Observation locators in footnotes become plain text. Local links to content
outside the exported tree become their visible label; links between exported
pages and links to source records remain links. Non-Markdown files are copied
byte-for-byte. File symlinks are dereferenced only when their resolved target
is inside `knowledge/` or `sources/`. Other file symlinks, symlinked
directories, and dangling symlinks are skipped and listed on stderr with the
reason: outside the exported areas, a directory, or dangling.

The root `index.md` links to area indexes. Each directory containing pages gets
an index; when a real `index.md` already exists, the generated index uses
`index.generated.md`, with a numbered suffix if that name is taken. Open
conflicts get warning callouts after resolvable target headings and are all
listed in `disputed.md`, including conflicts with stale targets. A bare article
path places the callout after a leading H1 or at the start of the body. Legacy
`#top` and `#title` targets also use that placement when no heading owns the
slug.
Malformed conflict questions, including those with unclosed front matter, are
listed in `disputed.md` with their parse errors, reported on stderr, and do
not stop the export. Gap questions are omitted.

`recent.md` lists the 100 newest commits that changed exported pages, newest
first, with each commit's date and subject followed by its changed pages.
Merge commits are compared with their first parent; the log follows the
first-parent history. Renames use the new path, while deleted pages appear as
unlinked paths. `--git-dir` reads history from a bare repository without
running Git against `--root`; this supports exporting a plain directory
created by `git archive`. `recent.md` requires Git 2.29 or later because
`--first-parent` implies first-parent diffs for merges starting with Git 2.29.
Without `--git-dir`, the content root must be a Git worktree. `--commit SHA`
limits `recent.md` to history through the selected full commit ID; the default
is the bare repository's `HEAD`.

Output Markdown uses UTF-8 and LF line endings. Every export writes its
inventory to `DIR/.kb-export`, including the SHA-256 hash of each file.
`--force` replaces a non-empty `DIR` only when its contents match the
inventory. It preserves the modes of files and directories at matching paths.
New paths use the default modes. The command reports up to ten unexpected,
missing, or changed paths. For an export with an older marker that lacks an
inventory, remove `DIR` by hand once before exporting again.
The command refuses a `DIR` that is itself a symlink. Export refuses `DIR`
when it equals home or is an ancestor of home, including `/`; a `DIR` inside
home is allowed. It refuses `DIR` when it equals, is inside, or contains
`--root`, the configured content root (`KB_CONTENT` or config), the Git
directory, or the Git common directory.

### `kb observe`

`kb observe` records one observation. It writes
`observations/pending/<YYYYmmddTHHMMSS>-<8 hex digits>.md` in the content
repository and commits only that file, with the subject `Observe: TITLE`.
Anything else that is staged stays staged.

```sh
kb observe --title "DNS caching" --body "The resolver caches answers for an hour."
kb observe --title "Meeting notes" --body - < notes.txt
```

- `--title` is one line and must contain text. `--body` must contain text. `-`
  reads the body from standard input to its end; a leading byte-order mark is
  dropped and CRLF line endings are stored as LF.
- On success, stdout is `Wrote: observations/pending/<file>` and the exit status
  is 0. A usage error prints the usage line and exits 1. Any other failure prints
  nothing to stdout, prints a message that begins `observe:` to stderr, and exits 1.
- The file records `project`, the absolute path of the git top level where the
  command ran (or that directory, outside a repository), and `host`, the host name
  up to its first dot.
- Before anything is written, the title and body are checked for possible secrets
  with detect-secrets' default plugins and filters. Each finding prints a line such
  as `observe: refused: possible secret (Secret Keyword) at body line 4`, then
  `observe: remove or redact it, then run kb observe again`. The secret itself is
  never printed, and there is no override. The generated fields are not checked.
- A write waits for the content repository's lock for `KB_LOCK_WAIT` seconds, a
  non-negative integer that defaults to 30. If the lock is still held, the command
  prints `observe: content repository is busy (waited <N>s for the lock)`, writes
  nothing, and exits 1.

The write takes one lock: an exclusive kernel lock on `<git dir>/kb.lock`, which the
kernel releases when the process exits.

Temporary files for a write live in `<git dir>/kb-tmp` and are removed on every
path. Writers acquire the common lock before creating or scanning shared scratch.
Files that hold supplied or transcript text use mode `0600` on POSIX. Scratch
files are created exclusively; a name collision leaves the existing file
untouched. `sync --dry-run` uses a standalone private temporary directory and
does not acquire the writer lock.

After a staging or commit error, `observe`, `gap`, and `sync` remove new files
only after confirming that Git did not commit them. If Git cannot establish the
outcome, the commands preserve the files and index and report that you must
inspect Git status and HEAD before retrying. If Git cannot remove the staged
paths during rollback, the commands keep the working files and report which
paths need inspection. Every writer that commits, `kb curate finish` included,
follows the recovery rule stated in `src/kb/commit.py`.

### `kb sync`

`kb sync` harvests finished Claude Code, Codex, and Goose transcripts, commits
the resulting observations, then fetches and rebases from `origin` and pushes
local commits. Transcript harvesting is **off** until `harvest_since` is set in
`config.toml`; `kb` does not install or enable the timer.

```toml
content = "~/Knowledge/content"
harvest_since = 2026-10-20T00:00:00Z
```

`harvest_since` is a time-zone-aware TOML datetime; use UTC. Messages before
it are ignored.
Claude transcripts are read from `$CLAUDE_CONFIG_DIR/projects` (default
`~/.claude/projects`), including subagents. Codex rollouts are read from
`$CODEX_HOME/sessions` (default `~/.codex/sessions`), including subagent
threads. Harvest skips Codex auto-approval reviewer sessions. Goose sessions,
including subagent sessions, are read from the SQLite database `sessions.db`
in Goose's sessions directory:
`$GOOSE_PATH_ROOT/data/sessions` when `GOOSE_PATH_ROOT` is an absolute path,
otherwise `$XDG_DATA_HOME/goose/sessions` (default
`~/.local/share/goose/sessions`), or `%APPDATA%\Block\goose\data\sessions` on
Windows. The database is opened read only, and a missing database means there
are no Goose sessions. A Goose session whose provider runs Claude Code or the
Codex CLI (`claude-code`, `claude-acp`, `codex`, or `codex-acp`) is skipped,
because that agent keeps its own transcript.

Harvest keeps user text, assistant text, and shell commands. It drops tool
output, reasoning, injected context, user `<system-reminder>` spans, and Goose
messages and text blocks that Goose does not show the user. A session is ready
after it has been idle for 60 minutes and its transcript ends on a complete
line. Idle time uses the newest record timestamp or file modification time,
whichever is later. For a Goose session, the session's `updated_at` stands in
for the modification time, and a session read from the database is always
complete. Ready sessions are processed oldest first, up to 50 per run. Each
transcript part becomes an observation; resumed sessions create later parts.
When transcripts share a message prefix, the first session to harvest those
message IDs owns them. If the later session has messages to record, its
observation names the owner of the shared prefix.

Harvest files two kinds of ready transcript straight into
`observations/archived/` instead of `observations/pending/`, so curation never
reads them. Each carries `triage: <rule>` in its front matter, in the same
commit as the rest of the run:

- `delegated`: the session has a parent. This is a Claude Code subagent, a
  Codex subagent thread, or a Goose subagent. The parent session holds the
  delegated task and its result.
- `curation`: the user invoked the `curate` skill in the session, so it is a
  curation run. Every part of the session is filed this way.

To curate a triaged transcript, move it to `observations/pending/`.
`kb curate triage` applies the same rules to transcripts already pending.

The title excerpt and message text are checked for possible secrets. A matching
message line is replaced with `[redacted: <detector>]`; when the title excerpt
matches, the title omits it. A session is skipped and reported on stderr if
redaction or observation validation cannot finish safely. The exit status is
then 1.

Harvest progress is reconstructed from committed observations in `HEAD`. If a
run stops before its observation commit, the next run removes that run's
uncommitted transcript observations and temporary scanner files, then retries
from the source transcripts. In `observations/archived/`, an uncommitted
transcript that carries `triage` is either an interrupted triage move or a
harvest leftover. When `HEAD` holds a pending file of the same name, the move is
undone: the pending file is restored from `HEAD` and the archive copy is
removed. Otherwise recovery removes the file if this host harvested it. An
archive that `kb curate` has not committed yet carries `curation_batch` and
stays. Re-running after a successful harvest does not
duplicate committed messages.

Transcript identity preserves explicit message IDs and UUIDs. When they are
missing, shell calls use the host's tool-call identity where available. A
synthetic command identity includes the app, original timestamp, role, retained
text, and ordered commands in an unambiguous encoding. Repeated identical calls
without host IDs receive stable occurrence IDs within that identity group.
Appending records does not renumber earlier calls. Text-only synthetic IDs and
Goose identities retain their previous rules.

New transcript observations record the complete ordered `message_ids` list as
well as the existing first and last pointers. This additive field identifies
exactly which messages the observation owns; old files remain unchanged. A
malformed list refuses harvesting rather than silently discarding saved state.

For older observations without the list, reconstruction uses the old identity
and first-occurrence deduplication rules to identify the messages actually
retained. The parsers keep transient legacy identities for this comparison.
Calls previously dropped by an identity collision are recovered separately,
including calls before a saved endpoint or at the same timestamp. If the
original transcript is absent, an available copy of its prefix with matching
legacy endpoints supplies the range. With no matching copy, the existing
endpoint-only ownership fallback remains.

Subsequent harvests exclude the exact messages already committed for that
session. Recovered holes in a shared legacy prefix do not turn the rest of that
prefix into new fork content. Ordinary nonleading shared IDs retain their
existing behavior. A genuinely missing pointer still produces the existing
rewrite warning and timestamp fallback; timestamp fallback does not implement
identity compatibility.

Writers and sync recovery validate fixed content directories before scanning
or changing them. A symlink in a directory component, whether it points inside
or outside the content root, is refused. Recovery leaves individual symlink
entries inside `observations/pending` untouched. This rule applies to fixed
writable paths; readable article symlinks follow their own rules.

Options:

- `--status` fetches `origin` and reports `Ready`, `Waiting`, `Ahead`, and
  `Behind` counts. It does not harvest or change the branch, index, or working
  tree; the fetch may update remote-tracking refs.
- `--no-push` harvests and commits, then fetches and rebases, but does not push.
- `--dry-run` lists each planned part as
  `<app> <session> part <n>: <m> messages, <bytes> bytes, <k> redacted lines`,
  with `, triage: <rule>` appended for a part that would be archived, followed
  by totals. It does not lock, fetch, or change Git state. Its
  temporary scanner files are removed before exit.

`--status` and `--dry-run` cannot be combined with another option. With
harvesting enabled, a regular run prints `Harvested: <n> session transcript(s)`,
with ` (<m> archived by triage)` appended when some were archived, and, when
there are messages, `Harvest totals: <n> messages, <n> bytes, <n>
redacted lines`. Regular runs and dry runs may also print `Redacted by
detector: ...` and, when transcript records were discarded, `Skipped transcript
records: <n> malformed line(s), <n> duplicate message ID(s)`. With harvesting
disabled, a regular run does not print a harvest line. Successful Git actions
print `Pulled: <n> commit(s)`, `Pushed: <n> commit(s)`, or
`Already in sync with origin/<branch>.` Status prints `Ready: <n> session(s)`,
`Waiting: <n> session(s)`, `Ahead: <n> commit(s)`, and
`Behind: <n> commit(s)`. A dry run prints one line per planned part and
`Totals: <n> sessions, <n> messages, <n> bytes, <n> redacted lines`.

Successful runs exit 0. `--help` prints the usage text and exits 0. Extra
arguments, invalid option combinations, and an invalid `KB_LOCK_WAIT` print
`Usage: kb sync [--status] [--no-push] [--dry-run]` and exit 1. An unknown
option prints `Unknown option: <option>` and exits 1. Other runtime failures
and skipped sessions go to stderr with the `sync:` prefix and exit status 1.
A dirty working tree prints `sync: uncommitted changes in <root>; not
pulling or pushing` and up to 10 paths; that notice alone exits 0 and leaves
pull and push for a later run.

A regular `kb sync` also records its outcome in `<git dir>/kb/sync-state.json`,
in the common Git directory, where Git never commits it. The record names the
run's outcome (`ok`, `dirty`, `held`, or `error`), the time of the last
successful exchange with `origin`, and the first diagnostic line. A held run
records the unpublished batch and preserves any harvest commit warning. Other
messages may contain a local path. The record stays in the common Git
directory and is never committed. `kb sync --status` and `kb sync --dry-run`
write nothing.
`kb doctor` reads this record and points a held run to `kb curate finish RUN`.

#### Install the user timer

The timer files are examples in `contrib/systemd/`; `kb` does not install or
enable them. After installing `kb` and setting its configuration, copy and
enable the files for your user:

```sh
mkdir -p ~/.config/systemd/user
cp contrib/systemd/kb-sync.service contrib/systemd/kb-sync.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now kb-sync.timer
```

The service defaults to `%h/.local/bin/kb`. Edit `ExecStart` in the copied
service file if `kb` is installed elsewhere. The timer runs every 15 minutes
and catches up after the machine was off.

#### Register the Windows task

`contrib/windows/register-kb-sync.ps1` registers a Task Scheduler task named
`kb-sync` that runs `kb sync` every 15 minutes. `kb` does not run it. Run it in
a normal PowerShell window after installing and configuring `kb`:

```powershell
powershell -ExecutionPolicy Bypass -File contrib\windows\register-kb-sync.ps1
```

The script uses the `kb` on `PATH`; pass `-Kb PATH` to use another. The task
runs only while you are signed in, so it sees your mapped drives and Git
credentials, and only while a network connection is up. Task Scheduler checks
for any network, not for `origin`, so a run away from `origin` still fails and
`kb sync` records the failure. `conhost --headless` keeps a console window from
opening. A run missed while the machine was off starts when it is next
available. Running
the script again replaces the task. Remove it with
`Unregister-ScheduledTask -TaskName kb-sync`.

## Upgrading from 0.6.6

Before upgrading, use 0.6.6 to finish and publish every open batch.

Upgrade every host that works on the same content repository together:

- 0.6.6 cannot read schema-4 page manifests, which `kb curate start --pages`
  and `--stale` write. Once such a batch is published, `kb curate start`
  and `kb curate triage` without `--dry-run` fail on every 0.6.6 host.
  `status` and `next` fail for that batch.
- 0.6.6 lint requires `verified`, and its pre-commit hook and finish also
  require `ttl` on changed pages. They reject pages created with `kb new` or
  edited with `kb edit meta ARTICLE ttl --unset` or
  `kb edit meta ARTICLE verified --unset`. Unsetting the other retired
  fields is compatible with 0.6.6.
- 0.6.6 has no footnote support. Its lint and hook reject footnote citations
  of `sources/` links and `Alex, YYYY-MM-DD`. For compatibility, the
  footnote definition must contain only the inline-code
  `observations/archived/…` locator. A prefix such as “observation” also
  fails 0.6.6 lint.
- Markdown links to numbered sections such as `page.md#1` pass 0.6.6 lint
  and fail the new lint. Replace them with heading anchors before editing a
  page that contains them so it can pass the new hook.

Retired fields and section markers produce deprecation warnings during
ordinary lint and publication. Run `kb lint --strict` to list the migrations
required.

## Setup and diagnosis

### `kb setup`

`kb setup` configures one machine. It sets the config file's `content` key,
installs the content repository's pre-commit hook, and can create a content
repository. It prints one line per resource: `Config:`, `Hook:`, and `Skill:`
(and `Init:` with `--init`; `Capture:` with `--enable-capture`). It exits 1 when
it refused any resource, and a refusal does not stop the other resources.

```text
kb setup [--content PATH] [--kb PATH] [--enable-capture]
kb setup --init PATH [--origin URL] [--kb PATH]
kb setup --print {instructions|allow-claude|allow-codex}
```

- `--content PATH` sets `content` to the absolute path and installs the hook
  in that repository. Without it, setup installs the hook in the configured
  repository and leaves the config file unchanged.
- The config edit changes only the top-level `content` line. It keeps every
  other byte, and the result must parse as TOML with no other key changed. A
  file that does not parse, starts with a byte order mark, or has a `content`
  key that is not a single-line basic string is refused, and the message names
  the file.
- `--kb PATH` names the `kb` that the hook calls. Without it, setup uses the
  `kb` on `PATH`. The path is made absolute without resolving symbolic links,
  and it must print `kb` followed by a version. A path with a single quote, a
  line break, or NUL is refused.
- The hook is a POSIX `sh` script. Setup writes it through the Git directory's
  `kb-tmp`, under the writer lock, and it honors `core.hooksPath`. Setup
  rewrites its own script when the bytes differ, for example after `kb` moves.
- A hook that kb did not write, including a symbolic link, is refused and left
  unchanged.
- Setup copies the packaged `knowledge-base` and `curate` skills into
  `$CLAUDE_CONFIG_DIR/skills/` (default `~/.claude/skills/`) and
  `~/.agents/skills/`. A `.kb-managed` marker records
  the package version. Setup updates only directories with that marker; it
  refuses foreign directories and symbolic links, and leaves their targets
  unchanged.
- `--init PATH` creates a content repository. It refuses a path that exists and
  is not an empty directory, and it refuses when `kb` cannot be found; both
  refusals come before anything is created. It writes the layout, with a
  `.gitkeep` in each empty directory, `.gitattributes` with
  `* text=auto eol=lf`, and an `AGENTS.md` policy stub. Then it runs
  `git init -b main`, installs the hook, and makes one commit,
  `Initialize knowledge base content`. When the hook is refused or the commit
  fails, setup removes what it created, leaves the config unchanged, and exits
  1, so `--init` can run again. `--origin URL` adds `origin` and pushes `main`.
  A failed push keeps the local repository, exits 1, and prints the
  `git push --set-upstream origin main` command that recovers. `kb sync` cannot
  make the first push, because it fetches `origin/main` first.
- `--enable-capture` writes top-level `harvest_since` at the current UTC second
  when the setting is unset; an existing cutoff stays unchanged. It does not
  run `kb sync` or enable the timer. Setup never enables the timer or edits host
  settings or instruction files.

### `kb setup --print`

`kb setup --print` writes host text to stdout and changes nothing. The
dotfiles install this text.

- `instructions` writes the instruction block between `<!-- kb:begin -->` and
  `<!-- kb:end -->`. Its content policy line imports the content repository's
  `AGENTS.md`. Claude Code loads the import, and Codex reads the same line as
  a path, because the dotfiles install one file for both hosts. The line needs
  a content path, from `KB_CONTENT` or the config file.
- `allow-claude` writes a settings fragment with `permissions.allow` set to
  `Bash(kb COMMAND *)` for each working-agent command, and also
  `PowerShell(kb COMMAND *)` on Windows. Claude Code on Windows runs commands
  through either tool.
- `allow-codex` writes a rules file with one `prefix_rule` per working-agent
  command, each with `decision = "allow"`. Install it as a regular file under
  `$CODEX_HOME/rules/`. Codex 0.165.0 skips a symlinked rules file.

The working-agent commands are `recall`, `read`, `map`, `links`,
`questions`, `evidence`, `observe`, `gap`, and `propose`. No rule approves another `kb` command or a
bare `kb`. Codex matches a rule against a command's argument list, so an agent
must call `kb` by name. The Codex matcher does not unwrap a shell wrapper such
as `bash -c`.

The dotfiles install the instruction block in each host's global file:
`CLAUDE.md` under `CLAUDE_CONFIG_DIR` (default `~/.claude`), and `AGENTS.md`
under `CODEX_HOME` (default `~/.codex`). They install the Claude rules in the
`permissions.allow` list of `settings.json` in the same directory, and the
Codex rules as a copied regular file, `rules/kb.rules`, under `CODEX_HOME`.
They install the timer
units in `~/.config/systemd/user/`, as the install section below describes.

### `kb doctor`

`kb doctor` prints one line per check, `PASS`, `WARN`, or `FAIL`, with the
check's name and message. Each `WARN` or `FAIL` line is followed by a `fix:`
line. The curation check names refs retained by a committed batch and points
to `kb curate finish RUN`. It reports a ref as orphaned when no linked
worktree has that batch's manifest and points to `kb curate abandon RUN`;
abandon checks branches, stashes, and rebase state before clearing those refs.
The missing worktree manifest alone does not prove that the batch is gone.
Doctor exits 1 when a check fails. It only reads: it
takes no lock, sets
`GIT_OPTIONAL_LOCKS=0`, never fetches, and writes no file. A check that cannot
gather its facts reports why, and the other checks still run.

| Check | Passes when | Warns when | Fails when |
|---|---|---|---|
| `version` | always | | |
| `config` | the content root resolves | | there is no content setting, the file does not parse, or the root is not a directory |
| `content` | a Git repository on a branch, with `origin`, a clean tree, and level with the last fetched `origin` | the tree is dirty, or the branch is ahead or behind | it is not a repository, HEAD is detached, or there is no `origin` |
| `gitattributes` | `* text=auto eol=lf` is in effect | the attributes differ | |
| `hook` | kb installed it, and its `kb` runs `--version` | | the hook is absent or foreign, or its `kb` is missing |
| `curation` | no unsettled batch or leftover refs | a batch is unsettled, committed but not published, has refs to clear, or has an orphaned ref | |
| `sync` | the last exchange was within 60 minutes | the last run ended `dirty`, `held`, or `error`, or the exchange is older | there is no record |
| `cache` | the token cache matches the evidence files or caching is disabled | the cache is missing or stale | |
| `scheduler` | on Linux, `kb-sync.timer` is active and either enabled or linked with the Ansible graphical session gate installed; on Windows, the `kb-sync` task is ready or running | the Linux timer is inactive or its schedule is missing or incomplete, the Windows task is missing or disabled, or the platform is not checked | |
| `capture` | `harvest_since` is set, the transcript roots are readable, and no ready transcript is older than 20 days | capture is disabled, a root is unreadable, or old ready transcripts exist | |
| `instructions` | each host's global file has the canonical block, with or without its content policy line | a block is missing or differs | |
| `skills` | both packaged skills at both host destinations match the package | a skill is missing, differs, or is unmanaged | |
| `allow-rules` | each host has every working-agent rule for its available shell tools and no broader `kb` rule | a rule is missing, a broader rule exists, or a Codex rules file is a symbolic link | |

`kb` stores `tokens.pickle` and `transcripts.pickle` under `$XDG_CACHE_HOME/kb/`
when `XDG_CACHE_HOME` is an absolute path. The default is `~/.cache/kb/` on
Unix-like systems and `%LOCALAPPDATA%\kb\cache\` on Windows. Each content
worktree gets a subdirectory keyed by its resolved path. Caching requires a
standalone Git worktree and a cache directory outside that worktree.

`kb doctor` reports old `cache/tokens.pickle` and `cache/transcripts.pickle`
files in the content repository as removable. `kb` leaves them in place and
rebuilds the caches at the new location as needed.

Decoded cache records are checked before reuse. Malformed fields make the cache
stale and rebuild it from source files, even when its fingerprint and file stats
match. Valid warm records are checked without tokenizing their source again.
The cache is a trusted local pickle; these checks run after unpickling and do
not make an untrusted pickle safe to load.

- `capture` reports Claude Code's `cleanupPeriodDays`, which defaults to 30.
  Codex retention is reported as `unknown`, because its configuration documents
  no retention setting. Goose's sessions directory is checked with the other
  transcript roots, and its ready sessions count toward the old ones.
- `scheduler` asks `systemctl --user` for the unit-file and active states of
  `kb-sync.timer`. For a linked timer, it checks for `kb-sync-session.timer`
  and `kb-sync-session.target` in `~/.config/systemd/user/` and verifies that
  `graphical-session.target.wants/kb-sync-session.timer` links to the startup
  timer. On Windows it asks Task Scheduler, through `powershell.exe`, for the
  `kb-sync` task's state. A missing `systemctl` or `powershell.exe` produces a
  warning, and macOS reports `not checked on darwin`.

## Windows

`kb` runs on Windows with Git for Windows and uv. Install both, then install
`kb` with Python 3.14:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
uv tool install --python 3.14 PATH\TO\knowledge-base-core
uv tool update-shell
```

Open a new window so `PATH` includes `%USERPROFILE%\.local\bin`, then run
`kb setup --content PATH` and `kb doctor`. `detect-secrets` needs PyYAML, which
has no Windows wheel for Python 3.15 yet, so uv would build it and that needs
the Microsoft C++ Build Tools. Python 3.11 through 3.14 install from wheels.

- `kb observe`, `kb gap`, `kb propose`, and harvesting commit to the content repository, so
  Git needs an identity. A fresh Git for Windows install has none:

  ```powershell
  git config --global user.name "Your Name"
  git config --global user.email "you@example.com"
  ```

- Git refuses a repository on a network share owned by another account, such
  as an `origin` on a NAS, with "detected dubious ownership". Trust each such
  repository by the UNC path that Git prints:

  ```powershell
  git config --global --add safe.directory '%(prefix)///server/share/content.git'
  ```

- Run `uv` and `kb setup` in a normal terminal, not inside the Claude desktop
  app. The app is a packaged Windows app, and Windows redirects what its
  processes write under `AppData` into the app's private storage. uv's Python
  and tools, and `kb`'s `%LOCALAPPDATA%\kb\config.toml`, would land where
  other programs cannot see them. Agents in the app can still read files that
  were written outside it.
- Write paths in a hand-edited `config.toml` with `/`, or in a literal string:
  `content = 'C:\Users\me\Knowledge'`. In a basic string, each backslash
  must be doubled. `kb setup` writes the escaped form.
- Git for Windows sets `core.autocrlf=true` system-wide. A content repository
  made by `kb setup --init` has `* text=auto eol=lf`, which overrides it, and
  `kb doctor` checks it. `kb` writes LF, stores CRLF from standard input as
  LF, and drops the byte-order mark that Windows PowerShell adds to piped UTF-8.
- The pre-commit hook is a POSIX `sh` script. Git for Windows runs it with its
  own `sh`.
- `kb setup --print allow-claude` includes `PowerShell(kb COMMAND *)` rules,
  because Claude Code on Windows runs commands through either its Bash or its
  PowerShell tool.
- Register the sync task as described in
  [Register the Windows task](#register-the-windows-task).
- A cloned `knowledge-base-core` keeps `.python-version` at 3.15; pass
  `--python 3.14` to `uv sync` and `uv run` on Windows. Tests that create
  symbolic links are skipped unless Developer Mode is on.

## Development

Requires [uv](https://docs.astral.sh/uv/) 0.13 or newer and [just](https://just.systems/).

The `.python-version` file selects Python 3.15. uv 0.13 or newer can
download its final release. The lower uv minimum in `pyproject.toml` lets
Dependabot update the lock on Python 3.11; CI tests that minimum.

```sh
just sync           # Install the locked development environment.
just hooks-install  # Install the pre-commit hook, which runs `just lint`.
just check          # Run lint, type-check, and test.
just eval           # Score retrieval against the question sets under tests/fixtures.
```

Run `just` to list every recipe.

Test coverage includes branches and Python subprocesses, including CLI and Git
hook executions. The E2E harness passes coverage's configuration into its isolated
environments. `just test tests/e2e --cov-fail-under=0` reports E2E coverage alone;
`just check` enforces the 90% floor across the full suite. `just package-check`
separately validates the installed wheel in a clean environment.

## Releasing

```sh
just release patch  # Or minor or major. Runs `just check`, then commits and tags.
git push origin HEAD vX.Y.Z
```

## License

[CC0 1.0 Universal](LICENSE.md)

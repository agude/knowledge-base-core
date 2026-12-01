---
title: Section Metadata
updated: 2026-10-20
conflict: unresolved
---

# Section Metadata

<!-- kb-section: effective=2026-09-20; status=current -->

The comment above is before the first H2, so it has no effect.

## Valid override

<!-- kb-section: effective=2026-08-01; status=current; sources=observations/archived/20260412T101500-a1b2c3d4.md, observations/archived/20260903T120000-c3d4e5f6.md -->

Text after the valid comment.

### Inherits the parent's sources

<!-- kb-section: status=current -->

This H3 takes sources from its H2 and status from its own comment.

## Blank lines before the comment

<!-- kb-section: effective=2026-07-01 -->

Text.

## Multi-line comment

<!-- kb-section: effective=2026-05-05;
     status=current -->

Text.

## Comment after body text

Body text first.

<!-- kb-section: effective=2026-01-01 -->

Text.

## Comment with trailing text

<!-- kb-section: effective=2026-06-01 --> trailing prose

## Comment inside a fence

```markdown
<!-- kb-section: effective=2025-01-01 -->
```

## Unknown keys and bad pairs

<!-- kb-section: effective=2026-04-04; colour=blue; nonsense; status=current -->

Text.

---
trigger: always_on
description: Run kb outside the terminal sandbox
---

Run each `kb` command by itself, with `BypassSandbox` set to true. The terminal
sandbox hides the `kb` configuration and blocks writes to the knowledge base, so
a sandboxed `kb` fails with `no content repository`. Keep every other command in
the sandbox, and do not join another command to `kb` with a pipe, `&&`, or `;`.

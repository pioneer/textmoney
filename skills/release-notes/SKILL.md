---
name: release-notes
description: "Write the user-facing release notes of a TextMoney release from its prepared context, for alphas and stable releases."
---

# Release Notes

Write the notes a user reads on the release page. Final-state, short, no tooling. An alpha is only a short list of what changed.

1. Get the context with `uv run inv release-notes --version X --context-only`. Skip
   this when `inv release --auto-notes` already gave you the context path.
2. Read the whole context. For a commit whose subject does not make the user impact
   clear, read its diff with `git show`.
3. Keep only changes a user can notice. Leave out CI, tests, build and release
   tooling, refactors, agent docs and internal docs.
4. Describe the final state. When several commits in the range change the same
   thing, write one bullet for the result; drop what was added and removed within
   the range. For a stable release the alpha notes are input, not text to join.
5. Format: `### New`, `### Improved`, `### Fixed`; omit empty ones.
   - Prerelease: only the list of changes, at most 6 bullets of one short sentence
     each (under 25 words), under 800 characters in all. No testing instructions.
   - Stable: group bullets by screen or area, with no alpha-by-alpha history. When
     the context says `Highlights: yes`, start with `### Highlights`: 2-4 sentences.
6. Style: English, one line per bullet, everyday words, screen and button labels
   exactly as users see them, no code identifiers, file names, commit hashes or
   agent/tool names. Mention an issue as plain `#N` only when useful, never after a
   closing keyword.
7. Never invent changes. When unsure what a commit does for users, leave it out (or
   ask, in an interactive session). Use synthetic data only; never copy personal or
   financial data from commits. No "generated with" or co-author lines.
8. Output only the notes Markdown. In an interactive session write
   `build/release-notes/v<version>.md`, show it to the maintainer, and only then run
   `uv run inv release`.

Example (made-up features):

```markdown
### New
- Pin a favourite category to the top of the category picker.

### Fixed
- The total on the Reports screen no longer drops the last day of the month.
```

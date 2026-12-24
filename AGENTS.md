# Repository Conventions

- Read [docs/architecture.md](docs/architecture.md) before architectural changes.
  Keep this a small reusable template, not a feature demo or empty enterprise scaffold.
- Use uv for Python/dependencies and `uv run inv ...` for project operations.
  Invoke is the only task runner. Keep configuration in pyproject.toml and retain
  uv.lock. Do not introduce requirements.txt, other package managers, shell task
  wrappers, Makefiles, or alternative task runners.
- Use imperative Flet 1.x. Before changing Flet code, query the configured Flet
  MCP for exact APIs, event types, enums, icons, examples, CLI, and packaging
  settings. Await async methods in async handlers. Do not guess from older Flet.
- Every tappable mobile UI element must show immediate, visible tap feedback
  inside the touched element, app-wide: rows/cards, buttons, navigation,
  expansion affordances, filters, paging and dialog controls. Reuse native
  ripple/highlight feedback; add it where missing, clipped to the target bounds.
  Feedback belongs to the original tapped element, not just its context menu.
  Cancel feedback appropriately during scrolling without opening menus or
  executing actions. Do not make non-interactive content tappable merely to
  animate it. Verify this behavior when adding or changing UI interactions.
- Keep domain code Flet-free. UI calls domain/services; integrations belong behind
  service/infrastructure boundaries introduced only when needed. Avoid import
  side effects and hidden global mutable state.
- Journals must follow standard Beancount syntax and semantics as strictly as
  possible; prefer native constructs (`open`/`close`, links, tags, options).
  Any extension (app-specific metadata keys, `custom` directives, reserved
  account conventions, or other nonstandard data written to the journal) must
  be explicitly discussed with and approved by the maintainer first. Approved:
  `name` on `open` for display names (refried's Fava convention, matching
  Beancount's commodity `name`; replaces `display-name`), transaction `time`
  as a quoted local `"HH:MM"`/`"HH:MM:SS"` string (beangulp/autobean-format
  convention; replaces `timestamp`), and Fava `custom "budget"` directives.
  `textmoney-active` on `open` is approved for visibility/reactivation (not
  accounting closure). Reimbursements may use native shared links; opening
  balances and adjustments use the existing reserved equity accounts.
  Do not generate transaction `id`, `timestamp`, `textmoney-kind`,
  `textmoney-expense-id`, or `textmoney-fee-mode` metadata. Store fee-category
  defaults locally, not in the journal. Preserve unrelated user metadata.
- Never swallow integration failures. Use explicit error semantics and useful
  traceback-preserving logging. Never log credentials, raw headers, private
  payloads, or sensitive URLs; defensive redaction is not permission to log them.
- AI prompts and parsers must stay provider-, bank-, merchant-, app-, account-,
  and user-agnostic. Never hardcode a maintainer's real notification sample,
  named financial institution, merchant, package ID, account/category pattern,
  or personal wording into product prompts or parsing code. Keep only generic
  syntax and accounting invariants in production; real examples belong solely
  in synthetic tests.
- Public text is written for human readers first. Do not add provenance notices
  for AI tools or coding agents to GitHub issues and comments, pull request
  descriptions, commit messages, release notes, user documentation, or code
  comments: no embedded agent prompts, session links, or "generated with" lines.
  AI co-author trailers are allowed, including Copilot and other AI co-authors,
  and existing history is not rewritten to remove them. Ordinary mentions of AI,
  including the product's own AI features and README discussion, are fine.
  Issues follow [Writing tickets](#writing-tickets) and contain no instructions
  addressed to an agent. Public text and screenshots use synthetic data only.
- Add focused tests for changed behavior and failure paths. Run format, lint,
  Pyright, and tests through Invoke. Finish with `uv run inv check`; disclose
  untested platforms or blocked checks.
- Whenever a feature or a UI bug fix can be driven through the real window, add or
  extend real-window tests in `ui_tests/` (see [testing](docs/testing.md)) alongside
  the unit tests: the main flow, a refusal or cancel that writes nothing, and each
  layout (phone and desktop). Run the new and affected ones with
  `uv run inv test-ui --keyword ...`, and the whole suite once at the end when a
  shared screen changed; it is not part of `check`. If a behavior cannot be driven
  there (for example needing a key the tester cannot press), say so and cover it
  with unit tests and a manual checklist item.
- A ticket that changes something people can see or do in the Android app also gets
  Android UI tests in `ui_tests/android_app/`, run on an emulator with
  `uv run inv test-ui-android --keyword ...`: at least the main flow, checked in the
  saved journal when it saves, plus a cancel or refusal when the flow uses Android's
  own screens (folder picker, permissions, system Back). They come on top of the
  Linux tests. Leave them out only when Android is not affected, and say why. They
  run against a Dev APK of the change, so ask the maintainer before building one.
  Until the emulator task exists (#159), report the Android tests as missing.
- Label a ticket `Android UI tests passed` only after its Android UI tests have
  passed on the emulator. `UI tests passed` covers the Linux real-window tests only.
- For a new app, replace names/identifiers and assets/icon.png. It is the only
  maintained 1024-square icon source; Flet generates platform icons. Do not add
  duplicate icon sets or mandatory splash artwork. Never ship the template icon.
- Read the relevant local skill before working: [initialize-app](skills/initialize-app/SKILL.md),
  [implement-feature](skills/implement-feature/SKILL.md), [fix-bug](skills/fix-bug/SKILL.md),
  [debug](skills/debug/SKILL.md), [review](skills/review/SKILL.md),
  [release-notes](skills/release-notes/SKILL.md), or [flet](skills/flet/SKILL.md).
  These root skills are explicitly routed here; agents need not assume their
  editor auto-discovers this directory.
- Never commit secrets, generated output, signing keys, or local environments.
  Do not commit or push unless explicitly requested. Preserve unrelated work.

## Writing tickets

A ticket is read by a person first. Short is the default.

- Title: the outcome or the problem in plain words.
- Open the ticket body with two to four short sentences, at most 60 words,
  giving enough background to be understood without prior conversation. Say
  what is wrong or missing and what should happen instead.
- For most tickets, add only `## Done when`: up to five checks of behaviour a
  user can observe. A small ticket may contain only this opening paragraph and
  the title.
- Add `## Details` only for facts the implementer cannot easily find in the code
  or docs and could get wrong without: reproduction steps, a decision already
  made, a relevant constraint, a non-obvious limit, what is out of scope, or an
  open question that needs the maintainer's answer. Omit the section otherwise.
- Aim for under 200 words in total. Go over only when the details above need it;
  split a ticket that covers several independent changes.
- Say each thing once. Do not restate repository conventions (tap feedback,
  translations, tests, Android Back), describe how the current screen works
  beyond what the problem needs, or pad with empty sections.
- Use everyday words and the labels the user sees, not code identifiers.
- Do not invent requirements or open questions to make a ticket look complete.

## Working rules

- Work directly on `main`, one task at a time; do not create branches or
  worktrees. If there are uncommitted changes when you start, tell the user
  and wait.
- When asked to implement a ticket, set its GitHub issue status to
  In progress before starting. This is the status on the issue itself (GraphQL
  `setIssueStatus`), not a label or a Projects board.
- Never close a ticket or set a closing status (Done, Not planned, Duplicate),
  not even after commits, merges or pushes: the maintainer closes tickets
  manually. Reference tickets as `Refs #N`; never put a closing keyword
  (`close`, `fix`, `resolve` or their variants) before an issue number in a
  commit message or pull request description.
- Bugs follow [fix-bug](skills/fix-bug/SKILL.md), features follow
  [implement-feature](skills/implement-feature/SKILL.md), and UI work also
  follows [textmoney-ui](skills/textmoney-ui/SKILL.md).
- For UX changes, show a short plan and wait for approval when there is a real
  choice. Put temporary plans and mockups in a git-ignored folder under `build/`.
- Before starting a task, look in the git-ignored `build/` folder (for example
  `build/notes/`, `build/perf/`) for notes, comments and implementation plans on it.
  They may exist only on the maintainer's machine; if they do, read them first and
  save new findings and plans there too.
- Verify Flet behaviour through the Flet MCP or the installed package; keep the
  MCP requirement above for exact APIs. Agent configurations live in `.mcp.json`,
  `opencode.json`, and `.codex/config.toml`. If a runtime exposes no MCP tools,
  use the installed package as the fallback and mention it briefly.
- Use synthetic data only; never copy data from attached screenshots into files.
  Do not make real AI provider calls.
- While working, run only affected tests. Run `uv run inv check` once at the end,
  in the background with a log under `/tmp`, and wait for the result.
- Do not build APKs or upload artifacts unless asked. Finish with: changes, test
  results, and what to check on the phone.
# Account and category icons

Use **Choose icon** while creating an account/category, including quick category
creation from a transaction, or in an existing entity's Edit dialog. Accounting
lists do not have separate icon-changing buttons.
The picker identifies the account or category by name and code. For a new entry
these are the current form values, labeled as an unsaved draft; fields not yet
entered are identified as such.
Icons are optional. In a creation form, the picker saves only a draft and shows
a preview; the assignment is written only after creating the account/category.
Canceling the picker keeps the previous draft; canceling creation discards it.
At phone widths (up to 599 logical pixels) the picker is full screen, also when
opened over a creation or Edit dialog, with Cancel and **Save icon** below the
scrolling body. Wider layouts keep the 420-pixel popup. System Back closes an
open sample chooser or search view first, then cancels only the picker.
The picker groups the current draft under **Selected icon — will be saved**,
including its source/license and Remove icon. Select a candidate, then Save icon;
Remove icon also requires Save icon.
An Edit dialog shows the current icon and updates its preview when the picker
saves a replacement or removal; icon changes are saved independently of edits
to the entity's other fields. Both forms show a **Choose icon** heading above
the preview and right-aligned icon-only **Choose icon** and **Remove icon**
buttons; their tooltips identify the actions. Use **Remove icon** to open a
confirmation dialog, then Delete to confirm or Cancel to keep the icon.

- **Choose icon** searches offline snapshots of all four collections formerly
  searched online: Material Icons, Material Symbols, Simple Icons and SVG Logos.
  The snapshots contain over 31,000 icons that pass the existing safety and
  proportion checks. Search recognizes icon names, collection aliases, categories,
  and common English, Ukrainian and Russian category terms; up to 100 matches are
  shown in the search dropdown. Icons already assigned to accounts or categories are included too.
  Typing in the focused search bar opens the suggestions without an extra tap.
  Suggestions refresh as you type, including when deleting or clearing the query;
  no Enter press is needed. Searching does not change the selected icon.
  Up/Down moves native keyboard focus through the suggestions (scrolling the
  focused item into view); Enter chooses that icon without saving the dialog.
  Escape closes the suggestions first, then a subsequent Escape cancels the icon
  dialog. With suggestions already closed, Escape cancels the dialog immediately,
  including after an icon was selected.
  The target name/code values are bold, and dropdown messages have inset padding.
  Search stays on the device.
- **Import image** uses Flet's file picker with `with_data=True`, including on
  Android; imported bytes are not treated as filesystem paths. Users must have
  the rights to use their images. Importing/resizing does not change those rights.
- **Create with AI** is optional and appears when the selected image-generation
  or image-understanding model has a saved API key. Otherwise the picker explains
  how to configure AI Settings. Each AI button is enabled only for its own model,
  with a hint naming what is missing. To generate, enter a description and
  explicitly start generation; the description
  and app instructions are sent to the configured provider and may incur charges.
  Press Enter on a physical keyboard in the description field or choose
  **Generate icon** immediately below it to start generation. Progress, cancellation
  and errors appear beside this action; a successful result replaces the draft
  in the selected-icon panel and is not saved until Save icon. Generate again
  replaces that draft only after another successful request.
  At phone widths, focusing the description scrolls it to the top so that
  Generate stays above the on-screen keyboard. Once the selected icon differs
  from the one the picker opened with, **Save icon** becomes the filled button
  and Generate takes a quieter tone.
  **Settings → AI → Adapt generated icons to the theme** is on by default.
  It applies to future generations, not imports or existing assignments. Neutral
  shapes follow the theme foreground while colored accents remain fixed.
  Turn it off to preserve all original colors, including neutral artwork.
  Adaptation is heuristic: neutral shading can lose detail and muted colors may
  be treated as neutral. Opaque or empty results are rejected with an explanation
  while retaining the previous selection; no automatic paid retry is made.
  A compact **Reference icon (optional)** field appears before the description,
  keeping the prompt, Generate and selected result together. It defaults to
  **No reference** and opens the [sample chooser](#sample-chooser). The field
  previews the specific icon that will be sent, with its name and its place in
  the tree. Choosing a reference does not change the selected-icon draft or save
  anything; selecting another catalogue result does not change the reference.
  Only the chosen image, not its category/account name or code, is sent when
  generation starts. The field handles both opting in and choosing the source,
  without a separate checkbox.
  Vector icons are rendered
  locally as a PNG for the provider; monochrome vectors are sent in black on a
  transparent background regardless of the theme used for the preview.
  The app instructions favor a simple monochrome Material-like icon with thick
  strokes for small sizes, preferring fewer, larger elements when in doubt and
  simplifying secondary details that would be unclear at 16 pixels, unless the
  description explicitly requests a different style.
  When a reference is included, the instructions ask the model to preserve recognizable
  features unless requested otherwise. Only the
  user's description is shown in the picker. Review the result before Save;
  cancelling generation or the picker keeps the previous selection. Generated
  images are marked as AI-generated with unverified rights; check the provider's
  terms and your rights before using them. Reference-based results also retain
  the reference icon's source, attribution and license information for review;
  that information does not establish the generated image's license.

## Sample chooser

Tapping the reference field opens a chooser that is full screen at phone widths
and a 420-pixel popup on wider layouts, also in creation forms. Tapping a row
applies it and closes the chooser; Cancel, Escape or system Back keeps the
previous choice. It shows no account or category codes.

- Above the trees are **No reference**, **My picture…** (which then opens the
  system file picker) and, if the picker opened with an icon, that icon.
- **Categories** and **Accounts** are separate tabs. Categories are grouped under
  Expenses and Income, accounts follow their hierarchy under own money and loans.
  A level without a name of its own shows the last part of its path, and rows are
  ordered by path, as on the Categories screen.
- The chooser opens on the tab of the edited kind, with the edited entry's root
  and parents expanded and the other root of that tab collapsed. A new entry
  whose root is not known yet expands both. With a reference already chosen, it
  opens that tab and branch and marks the row.
- Only entries with an icon can be chosen. A parent without one only expands its
  branch, and branches without any icon are left out. Tapping the name of a
  parent with an icon chooses it; its arrow expands it. Inactive entries are
  offered and labeled. The edited entry is not repeated when it is already
  offered as the opening icon.
- Search covers both tabs, listing the edited kind first with a count for each.
  It matches the displayed names of an entry and its parents, but not the names of
  the four roots or any codes. Search stays on the device.

## Your own picture

Choose **My picture…** in the sample chooser to open the system file picker
(PNG, JPEG or WebP). Cancelling it, or choosing an unusable file, keeps the
previous reference. Two candidates are computed on the device and shown as tiles:

- **Whole picture** fits the entire picture, with its background, into a square.
- **Trimmed margins** removes a uniform background reaching the edges, trims the
  empty margins and adds a small even margin. It is omitted if nothing would remain.

**Cut out emblem (AI)** asks the image-understanding model for the bounding box
of the emblem without caption text; the description is an optional hint. The
model returns coordinates only. The app crops the original-resolution picture,
removes the edge background, trims and squares it, and selects a new
**Emblem only** tile. Pressing the button again retries and replaces that tile.
An invalid, empty or out-of-picture box reports an error and keeps the selection.

Tapping a tile puts it into the selected-icon panel; nothing is saved until Save.
These candidates keep their colors and are never theme-adapted, so a dark mark
may be faint on the dark theme. The background is flood filled from the edges
only: enclosed areas, such as the inside of letters, remain opaque. Background
detection is a heuristic for uniform colors, not photographic subject removal.
**Generate** redraws instead, sending the whole picture as the reference.

Nothing is sent until an AI button is pressed. Either button then sends a PNG
copy of the whole picture, at most 1536 pixels per side and within the AI request
limit. The section, including these local tiles, requires at least one usable
image model. A source picture can be up to 10 MiB, with sides from 48 to 8192
pixels, at most 40 megapixels and an aspect ratio of at most 10:1. These limits
apply only here; stored icons and **Import image** keep theirs. Results are
ordinary icon assets marked as user-provided with unverified rights.

Material Icons and Material Symbols are preferred for their consistent
monochrome style at small display sizes. Simple Icons and SVG Logos are also
available, preserving their original color treatment where applicable. Candidates
that fail the existing SVG-safety or proportion checks are excluded. Search also
includes previously assigned icons and their original attribution.

## Validation and display

Every bundled/imported/generated candidate is validated before appearing. Inline images display
at **16 logical pixels** with proportions preserved; the selected picker preview
uses **48 pixels**. The optional reference preview uses **48 pixels** on phones
and **40 pixels** on desktop; vectors are captured from it at three times that
size and reduced to **96 pixels** for generation.
Transaction rows use a **25.92-pixel** leading image in a 40-pixel-wide rounded,
theme-aware secondary-container background spanning the title and details.
Selected budget categories and default-account/commission settings use the same
16-pixel artwork centered in a 24-pixel slot as transaction-form dropdowns.
Parent-category selectors use that same selected-icon slot. Category menu labels
inherit native menu typography, matching account menu label size and weight.
Budget deletion confirmations retain the category's assigned icon.
Stored artwork and existing
assignments are unchanged by display sizing:

- PNG/JPEG/WebP: non-animated, at most 2 MiB input, each side 48–4096 pixels,
  aspect ratio between 1:2 and 2:1. Re-encode as PNG, remove original metadata,
  downscale to a maximum 96-pixel square and add transparent padding. Smaller
  accepted images are not upscaled. The original import is not modified.
- SVG: scalable dimensions are accepted, but a finite positive `viewBox`, the same
  aspect-ratio bounds and a small inert paths/shapes subset are required.
  Scripts, references, embedded images, styles, filters, DTDs/entities and other
  unsupported constructs are rejected. Some otherwise legitimate complex SVGs
  therefore require conversion to PNG outside the app.
- Monochrome catalogue icons follow the current theme color. Imported images and
  colored logos retain their colors. Newly generated transparent artwork is
  fitted into the same visual footprint as a Material icon; single-tone
  neutral artwork (including slightly warm or cool grays) follows the current
  theme when adaptation is enabled. Mixed-color generated icons use separate
  fixed-color and theme-tinted neutral layers, so a red heart can stay red while
  its neutral hand stays visible in both themes. Layers retain combined opacity
  and are derived locally from the retained artwork. With adaptation disabled,
  all generated colors and opaque backgrounds are preserved and may not contrast
  with both themes.
  Previously saved icons are unchanged. Search results display at 16px.
  Transaction-form dropdowns center the same artwork in a fixed 24px icon slot.

Assigned icons appear in lists, balances, transaction movements/details,
account/category and parent selectors, commission/default-account settings,
daily/Overview reports and budget trees/filters/definitions. Labels, technical
identities and hierarchy indentation are retained.
Transaction movements with icons use consistent source/destination columns, including
opening balances and rows without a description. Inline amounts do not move the
arrow; the destination column has extra room for the amount on narrow screens.
Long account/category labels truncate instead of overflowing.
In both Operations and Home's recent activity, expense, income and reimbursement
category icons move to the leading slot. Transfers use the destination account's
icon there; opening balances use the opened account's icon. That icon is not
repeated beside its movement label. Other account icons stay inline. Rows without
an assigned leading icon keep their existing layout; no fallback artwork is added.
Theme colors, image proportions and attribution are retained.

## Storage and synchronization

The selected journal folder contains **`textmoney-icons/`**, accessed through
ordinary desktop files or the existing Android SAF grant. No icon metadata is
written into Beancount. Synchronize this entire directory with the journal.
Assignments include normalized image bytes, source, attribution, license ID/URL
and full catalogue license text, so both rendering and attribution work offline.
New adaptive assignments also include an `adaptive_neutrals` flag; the original
normalized artwork is retained and the display layers are reconstructed on load.
Older records without the flag retain their original rendering. Devices reading
new adaptive records must run a version supporting this flag; older clients
reject unfamiliar fields rather than silently displaying them incorrectly.

Sidecars are immutable content-addressed JSON revision records. They include
previous assignment heads; removals are explicit tombstones. Desktop publishes
a flushed staged record without replacing an existing record. SAF creates a new
document and verifies its name and bytes; **this is not an atomic SAF write**.
Neither icons nor failures modify the journal or its backups.

Conflicting concurrent assignments are reported, not silently chosen by clocks.
Reopen Choose icon on an affected entity and save to resolve its known heads.
Missing parent records report incomplete sync; damaged or renamed conflict
copies produce a visible error. An interrupted SAF record may require restoring
or removing that damaged sidecar from a verified independent copy; the app does
not automatically delete it. Previously loaded icons may remain visible with an
error notice until a successful reload.

Sidecars reload on attachment, explicit Reload and approximately every 30 seconds.
Saving rechecks current assignment heads. Local category subtree migrations move
assignments after the journal commit; display-name changes keep the same ID.
Entity deletion writes an icon tombstone after journal deletion. These auxiliary
operations are not part of the journal's atomic commit; post-commit failures
explicitly distinguish the already-saved journal from failed icon maintenance.
Creation also commits the journal before its optional icon sidecar. If icon
saving fails, the creation dialog closes and a visible error explains that the
entity already exists. Fix icon storage and use **Choose icon** on that entity;
open its Edit dialog rather than creating it again.
Large icon migrations may need several immutable records.

History is intentionally retained rather than deleted under a sync client.
Limits are 384 KiB per record, 4096 records and 16 MiB total per icon directory.
There is no automatic history compaction; archive/rebuild a full directory only
with all devices closed and after keeping an independent copy. Old records must
not be individually pruned because later revisions can refer to them.

On desktop and Android, each assigned icon is also copied into the app's private
cache directory (`entity-icons-v1`, named by the image's SHA-256). Screens then pass
a file path instead of the image bytes, so switching screens no longer re-sends
every picture. Copies of icons that are no longer assigned are deleted whenever the
icons reload. The cache is not part of the journal, is never synchronized and can be
deleted at any time. Web previews keep sending image data. If the cache cannot be
written, the app logs the failure and falls back to sending image data.

## Licensing

Bundled Google Material Icons and Material Symbols are Apache-2.0. Simple Icons
and SVG Logos are CC0-1.0. Their source snapshots and full license texts are in
`src/app/icon_catalogue/`. Previously assigned Arcticons assets retain their
CC-BY-SA-4.0 attribution and license; the full text remains bundled.
The picker exposes source and license information for the selected asset.
Normalized artwork is marked as modified; CC-BY-SA assets retain their license.
Collection licensing does not grant trademark rights or override restrictions
that a brand places on its marks. Imported assets are marked user-provided with
unverified rights; the app does not invent an open license for them.

Sources: [Material Icons](https://github.com/material-icons/material-icons),
[Material Symbols](https://github.com/google/material-design-icons),
[Simple Icons](https://github.com/simple-icons/simple-icons),
[SVG Logos](https://github.com/gilbarbara/logos), and the
[Iconify collection snapshots](https://github.com/iconify/icon-sets/tree/master/json).

## Validation status

The implementation passed `uv run inv check`, Windows-target Pyright and
`uv run inv build-android`. APK inspection confirmed the catalogue, license texts
and native Pillow libraries are packaged. Synthetic browser checks covered
offline catalogue selection, attribution, image import, saving,
restart persistence, nested categories and daily reports at narrow widths.
The 16px display size was measured in browser-rendered Home balances/transaction
rows at narrow and desktop widths and in picker candidates.

Physical Android SAF icon operations, native image import/decoding and Windows
runtime behavior remain unverified. Before release, test each source on a phone,
restart offline, synchronize the complete sidecar directory to another device,
and verify that revoked folder access reports an error without changing the
journal. Build success and browser previews do not establish those behaviors.

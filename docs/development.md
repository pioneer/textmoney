# Development

## Setup and run

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Rust with
[rustup](https://rustup.rs): `uv sync` builds the [accounting engine](../engine/README.md) from
source, about five minutes the first time. rustup picks the pinned version from
`engine/rust-toolchain.toml`. On Windows also install the Microsoft C++ Build Tools.
Clone the repository, then use Invoke for project operations:

```sh
git clone https://github.com/pioneer/textmoney.git
cd textmoney
uv sync
uv run inv run
```

`.python-version` selects Python 3.13 for development;
the application supports Python 3.13 and newer. CI checks 3.13 on every desktop
OS and 3.14 on Linux.

Other useful commands:

```sh
uv run inv run --mobile   # Preview phone-width UI in a desktop window
uv run inv build-web-client  # Build extension-enabled browser preview client
uv run inv run-web        # Local browser UI preview
uv run inv check          # Format check, lint, Pyright (Linux, Windows, macOS), catalogs, tests
uv run inv test-ui        # Drive the real app on Linux under a virtual display; not part of check
uv run inv build-android-dev  # Standalone TextMoney Dev APK for phone UX testing
uv run inv test-ui-android  # Drive that APK on an Android emulator (Linux host); not part of check
uv run inv build-android-dev --upload-telegram  # Also send the APK to Saved Messages
uv run inv upload-telegram  # Upload the existing dev APK; --apk=PATH selects another APK
uv run inv build-android  # Local APK with the production application ID
uv run inv build-linux    # Linux x86_64 AppImage
uv run inv build-local    # Build for the current desktop OS
uv run inv version        # Highest published stable release version on GitHub
uv run inv --list         # All available tasks
```

This project has been developed with substantial AI assistance.
Review changes and test behavior rather than treating generated code or
documentation as evidence of correctness.
See [architecture](architecture.md), [testing](testing.md) and
[localization and planned Weblate configuration](localization.md).
For isolated external-engine setup and safe journal copies, use
[Beancount compatibility testing](beancount-compatibility.md#prepare-external-tools).
Published version history lives in
[GitHub Releases](https://github.com/pioneer/textmoney/releases).

`uv run inv setup` uses `uv sync --locked`. Add runtime dependencies with
`uv add PACKAGE` and development tools with `uv add --dev PACKAGE`; retain both
pyproject.toml and uv.lock. Review upgrades deliberately, verify current Flet MCP
contracts, then run `uv run inv check` and a real build. Flet runtime, CLI extras,
MCP, Secure Storage, and the local extensions' Python and Dart dependencies are
pinned together to stable 1.1.4.
Python helper subprocesses use Invoke's `sys.executable`, keeping translation
and diagnostic tools in the same uv environment on every host. They do not
resolve another `python` from the system installation or `PATH`.

Use `uv run inv run` for desktop or `uv run inv run-web` for browser UI previews.
Build the web client first and rebuild after extension or dependency changes;
see [Flet web development](flet.md#extension-enabled-web-development).
Desktop source runs automatically build the extension-enabled host client when
it is missing or stale. The first run and extension or dependency changes can
take several minutes and require the host build toolchain; build errors stop the
run. Flet's unattended build may install missing SDKs. `uv run inv build-local`
remains available for an explicit build.
Ordinary Python edits do not need a rebuild.
`uv run inv run --mobile` starts at 390 logical pixels and enables mobile UI
behavior, including full-width Main balance cards at compact widths and
mobile item menus. The window remains resizable. This is a UI preview:
storage and folder picking still use the host desktop platform. Run without
`--mobile` to use the normal desktop UI.
Folder selection is unsupported in web mode; the preview is not a browser
journal-storage implementation. See [web deployment limits](deployment.md).
Both hot-reload the source tree. Stop with Ctrl+C. Web binds to localhost, not the
LAN. Debug variants and log locations are documented in [debugging](debugging.md).
On Linux, `run` and `debug` prepare a branded client under
`build/linux-dev-client` and register a hidden desktop entry under
`$XDG_DATA_HOME/applications` (default `~/.local/share/applications`).
Its GTK identity is `dev.textmoney.app`, separate from the packaged app and other
Flet apps. This gives the development window a generated circular badge with
transparent corners and the canonical mint-and-teal ledger artwork without
modifying the built bundle. The adapter derives this copy from the host build,
including the popup keyboard extension, rather than Flet's stock client.
It checks the pinned client's binary
identity before patching the local copy and fails explicitly if it changes.
The runner supplies `FLET_APP_ID=dev.textmoney.app` so Wayland's application
identity matches that desktop entry. It starts Flet from `src` with an absolute
script path: otherwise Flet prefers an existing `build/linux` executable over
`FLET_VIEW_PATH`, bypassing the development client after a packaging run.
The desktop entry references a generated icon filename containing its content
hash, so GNOME/Wayland switchers do not reuse the previous artwork's cached
filename. Each launch refreshes this generated copy from the canonical asset.
Restart an already-running development window after changing the artwork.
Linux builds stage that circular derivative as `src/assets/icon_linux.png`;
Windows stages the same complete badge as `src/assets/icon_windows.png`.
Android builds and device-debug runs generate a padded `icon_android.png`
variant to keep the round ledger inside Android's adaptive safe circle.
These are generated, not maintained. See [branding](branding.md) for the
artwork and framing policy.
`.env.example` is documentation, not automatically loaded configuration. Set
variables in your shell/IDE; keep local `.env` files out of version control.
Telegram uploads use a local Telegram user session to send the APK to Saved
Messages. Set `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` from
[my.telegram.org](https://my.telegram.org), then run `upload-telegram` in an
interactive terminal the first time to authenticate. The task saves the pair in
`~/.local/share/textmoney/telegram/credentials.json` for later uploads. Set both
variables again to replace the saved pair, or unset both to use it; supplying only
one is an error. Delete the file to forget the API credentials. The credentials
are plaintext, not encrypted. On POSIX, the file and session directory are
restricted to the owner; on Windows, protect the directory using filesystem
permissions. The Telegram login session is stored in the same directory; deleting
the credentials file does not log out. Do not share or commit either. The standalone upload task defaults to the current
versioned dev APK and accepts `--apk=PATH` for another APK.
The terminal reports transfer progress in 5% increments.

## Refresh documentation screenshots

App images in the README and user guide can be regenerated from the current source:

```sh
uv run inv build-web-client  # Once, and after client/extension/dependency changes
uv run inv screenshots-setup # Install Playwright's matching Chromium
uv run inv screenshots
uv run inv screenshots --release=0.5.0 # Preview a future release label
uv run inv screenshots --next-release # Next patch after the published stable release
```

This requires the development dependencies, Flet's web build prerequisites and
Playwright's Chromium system libraries. Missing or stale web clients fail with
the rebuild command; rerun `screenshots-setup` after upgrading Playwright.
The web client may require network access to public Flutter/font CDN assets.
Capture runs headlessly without an Android device or desktop display. Linux is
validated; Windows and macOS browser capture are not yet validated.

The command reads HTML and Markdown image references in `README.md` and
`docs/user-guide.md`, resolving paths relative to each document and capturing
shared images only once. It selects only images under `docs/screenshots/`,
including Home, expense entry, navigation, Budgets and Reports.
Every selected image must have a known
capture scenario in `tools/screenshots.py`; unknown paths fail rather than
silently leaving a screenshot stale. The logo, unrelated images, unreferenced
screenshots and README text are left alone. After every capture validates, the
user guide's screenshot version/build caption is updated to match the images;
other guide text is preserved. A concurrent guide edit aborts replacement.

Captures use the real dynamic app and its extension-enabled web client, with
fixed English/light appearance, UTC, viewport sizes and pixel ratio. Each run
creates a temporary synthetic journal, icons, settings and fresh browser
contexts; it never opens your saved journal or browser profile. Sample
transactions and budgets use the first day of the current UTC month, so budgets
remain populated without future-dated transactions. Temporary data and servers
are cleaned up on success or failure.

By default the visible release version comes from `pyproject.toml`.
`--release` accepts a stable version such as `0.5.0`, or a prerelease such as
`0.5.0-rc1`, and overrides only that
displayed version, not the current source code, build number or release
metadata. This is useful for preparing images for a future release.
Alternatively, `--next-release` queries GitHub and increments the patch component
of the highest published stable version: `0.4.9` becomes `0.4.10`.
Drafts and prereleases do not advance that number. This option is mutually
exclusive with `--release`; it does not change the default local-version behavior.
Like `version`, it requires GitHub CLI access and fails explicitly if
the query fails or no stable release exists. Neither option publishes a release
or changes version metadata.
Desktop and mobile images capture responsive **layouts**, not native-device
screenshots. The driver waits for the intended UI states and validates PNG
dimensions and nonblank output before replacing any documentation screenshots.
Review the resulting images before committing them.

## Packaging

Keep version/build numbers increasing; do not reset them between releases.

All builds go through Invoke so asset staging, icon validation, host checks, and
release debug-marker removal happen consistently. `build-local` maps Linux to
Linux, Windows to Windows, and Darwin to macOS; it does not emulate another OS.
Platform-specific tasks reject incompatible hosts before starting a build.
The [version metadata](#version-metadata) below describes the authoritative
version/build fields.
Development APK builds produce `build/apk/textmoney-<project.version>.apk`.
For a temporary, standalone phone UX test, use:

```sh
uv run inv build-android-dev
```

Copy `build/apk/textmoney-dev-<project.version>.apk` to your phone and open it
to install **TextMoney Dev**. Allow installation from that source if prompted.
No USB debugging, connected computer or log streaming is needed to run it.
It uses `com.pioneer.textmoney.dev` and your local development signing key, so
it installs alongside the production app without replacing or uninstalling it.
Later builds from the same development key can update that Dev installation.
It retains normal logging and reuses the maintained app icon; identify it by
its **TextMoney Dev** launcher label. Configured production-signing environment
variables are ignored, as for `build-android`.

The Dev app has separate private settings and folder grants, but a folder
selected through Android SAF is still real external storage. **Use a separate
test journal folder**, not your production records. Uninstall only TextMoney Dev
when finished; this removes its settings/grants, not your external test journal.
This task leaves production/release and connected `debug-android` workflows
unchanged. Builds share staging/output directories; do not run them concurrently.
Flet may clear `build/apk` on the next APK build, so copy out artifacts you need.

Production builds collect standalone architecture APKs in `dist/android/`;
generated packaged version metadata is staged alongside assets and removed by `clean`.
Linux AppImage builds reuse Flet's bundled Linux output and produce
`dist/linux/TextMoney-<project.version>-x86_64.AppImage`.
Build staging also clears source-tree `__pycache__` directories: Flet's relative
path exclusions do not recursively match nested caches, which could otherwise
ship obsolete renamed-module bytecode. Source files are preserved.

| Tasks | Host / tools | Output |
| --- | --- | --- |
| `build-web` | Linux, Windows, macOS; Flutter | `build/web` |
| `build-android-dev`, `build-android`, `build-android-aab` | Linux, Windows, macOS; JDK 17, Android SDK | `build/apk`, `build/aab` |
| `build-ios` | macOS; Xcode 15+, CocoaPods 1.16+, provisioning/certificates | `build/ipa` |
| `build-ios-simulator` | macOS; Xcode and CocoaPods, no signing required | `build/ios-simulator` |
| `build-macos` | macOS; Xcode and CocoaPods | `build/macos` |
| `build-windows` | Windows; Visual Studio Desktop development with C++ | `build/windows` |
| `build-windows-installer` | Windows x64; Visual Studio C++ and Inno Setup 6 | `dist/windows/TextMoney-<version>-windows-x64-setup.exe` |
| `build-linux`, `build-linux-appimage` | Linux x86_64; Flet toolchain, GTK, media and AppImage build tools | `dist/linux/TextMoney-<version>-x86_64.AppImage` |

This table lists available tooling, not certified application support. Published
distributions target Android, Linux and Windows. iOS/macOS tasks remain
unvalidated application targets; the main developer does not have Apple devices
to test them. Web packaging does not add local-folder access.

Flet installs its required Flutter version when unavailable, and JDK/Android SDK
components for Android targets. Build and mobile-debug tasks pass `--yes`, so
those installs (including SDK license acceptance) proceed without a prompt; allow
disk space and downloads. `uv run flet --version --json` lists the Debian/Ubuntu
packages Flet requires for Linux builds (`linux_dependencies`, including `lld`);
CI installs exactly that list. Other distributions need the equivalent packages.
Plugins may add native
requirements. A WSL Linux environment builds Linux, not Windows; GUI use needs
WSLg or an appropriate display. On Apple Silicon some tools require Rosetta.
Run `uv run inv doctor` to inspect the actual host.

### Accounting engine

The Android, Linux and Windows builds first build the [accounting engine](../engine/README.md)
into `build/engine/wheels` and point pip at it; web, macOS and iOS builds do not include it.
Android builds also need NDK `28.2.13676358` (`sdkmanager "ndk;28.2.13676358"`) and the Rust
targets:

```sh
rustup target add --toolchain 1.100.0 \
  aarch64-linux-android armv7-linux-androideabi x86_64-linux-android
```

A toolchain under `build/toolchain` (`cargo` and `rustup` folders) is used instead when present.
The Android libraries link against the Python that Flet bundles; a Flet or Python upgrade stops
the build with the constants to update in `tools/engine_build.py`.

To raise the engine version, follow [engine/README.md](../engine/README.md#changing-it). After a
dependency change, `uv run inv engine-notices` regenerates the licence notices; a test fails until
they match `engine/Cargo.lock`.

### Linux AppImage

`uv run inv build-linux-appimage` builds Flet's Linux bundle and packages it as
a relocatable AppImage. `uv run inv build-linux` is an alias for the same
distribution build. The commands are Linux x86_64 only. Run
`uv run inv validate-linux-appimage` to extract the artifact and check its
architecture, launcher, desktop entry, icon, Python runtime and localization
resources. `uv run inv smoke-linux-appimage` launches it under Xvfb for a short
startup check and reads its window's `WM_CLASS` with `xprop` (x11-utils). These
checks do not exercise journal selection or real user data.

The AppImage desktop entry is named after the application ID Flet compiles into
the runner, and its `StartupWMClass` is the X11 class GTK derives from that ID
(first letter upper-cased, e.g. `Com.pioneer.textmoney`). The bundled GTK hook
forces GDK's X11 backend, so windows carry that class under Wayland too.
Integration tools such as Gear Lever rename the entry they install, so desktops
match the window through `StartupWMClass` alone; validation and the smoke test
fail if it differs from the runtime class.

The packager obtains the official linuxdeploy and appimagetool AppImages and
the GTK bundling plugin into ignored `build/linux-appimage-tools/`. Each
download is pinned to a SHA-256 digest in `tools/linux_appimage.py` and checked
before execution. appimagetool uses the versioned 1.9.1 release, not the mutable
`continuous` asset that can change underneath a pinned digest. The verified
appimagetool's embedded runtime is reused via `--runtime-file`, so
AppImage generation does not need an unverified runtime download. The Flet
bundle and dependencies are staged under a temporary AppDir in `build/`; the
final AppImage alone is placed in `dist/linux/`. `uv run inv clean` removes
these outputs and cached tools.

After linuxdeploy generates its GTK launch hook, the packager replaces only the
theme-selection portion with [the maintained theme policy](../tools/appimage_gtk_theme.sh),
before appimagetool creates the AppImage. A changed upstream hook fails packaging
instead of silently retaining its forced Adwaita default. Artifact validation
also checks that the replacement policy is present.

At startup the theme priority is nonempty `APPIMAGE_GTK_THEME`, then nonempty
`GTK_THEME`, then the GNOME `org.gnome.desktop.interface gtk-theme` setting when
running in a GNOME session with working `gsettings`. GNOME `prefer-dark` selects
the theme's dark variant unless it already specifies a variant; `default` and
`prefer-light` do not replace the chosen theme or force light Adwaita. On other
desktops, or without readable GNOME settings, GTK retains its native
XSettings/settings.ini selection. GTK supplies its built-in Adwaita fallback
when the requested theme is unavailable. Restart after changing the desktop
theme; live theme switching is not guaranteed.

Host `XDG_DATA_DIRS` are preserved ahead of bundled data (defaulting to
`/usr/local/share:/usr/share` when unset). GTK still searches `XDG_DATA_HOME` and
`~/.themes`; `GTK_DATA_PREFIX` points to the bundle's `usr` directory. This keeps
host GTK3 theme CSS, imports and adjacent resources discoverable while retaining
the plugin's bundled schemas, modules and loaders. The native GTK title bar and
Flet/Material styling are unchanged. See the [GTK checks](testing.md#appimage-native-gtk-theme)
for automated coverage and manual visual verification.

The unified release workflow builds on Ubuntu 24.04, validates and smoke-tests
the AppImage, and uploads it as a workflow artifact. The final publication job
attaches the selected platforms' binaries to a draft and publishes only after every
required build succeeds. See [one-command releases](#one-command-releases).

The Ubuntu 24.04 build target requires the packages reported by
`uv run flet --version --json`, plus `desktop-file-utils`, `file`,
`libgirepository1.0-dev`, `librsvg2-dev`, `squashfs-tools`, and `xvfb`.
Manjaro developers need the corresponding Flet GTK/GStreamer build
dependencies, `desktop-file-utils`, `squashfs-tools`, `file`, `curl`,
`gobject-introspection`, and `librsvg`; install them with the distribution
package manager. No Arch package or AUR helper is used for TextMoney packaging.
Running the AppImage on Manjaro needs a compatible x86_64 userspace and may
need the `fuse2` compatibility package; `APPIMAGE_EXTRACT_AND_RUN=1` is a
fallback when FUSE mounting is unavailable. The host still supplies glibc,
display-server integration, and graphics drivers. Ubuntu 24.04+ and Manjaro
are intended targets, but the runtime compatibility matrix has not been
exhaustively tested.

The AppImage startup smoke test streams launcher output so missing runtime
libraries and other early startup failures remain visible in release logs.

Flet selects the highest bundled Python satisfying `requires-python` (currently
3.14.7 for this range), not necessarily the local 3.13 interpreter. Web uses the
corresponding Pyodide runtime. Check Flet's build output when upgrading; add an
explicit supported build Python version only if a dependency requires it. Native
extensions need target-specific Android/iOS wheels or Pyodide support. Desktop
installation success alone is not proof of mobile/browser compatibility.

uv.lock fixes the development environment. Flet's target packager separately
resolves `[project].dependencies`; it does not consume uv.lock as a target lock.
Runtime Flet is pinned, but transitive target dependencies may still change.
Retain build logs/artifacts and test packaged outputs before releases. Do not
describe builds as bit-for-bit reproducible based on uv.lock alone.

The app uses `finance-saf` as a local uv path dependency. Flet's
`tool.flet.dev_packages` maps it to `extensions/finance-saf`, relative to the
project root (not `tool.flet.app.path`). Flet packages its Python module and
`flutter/finance_saf` package into native builds. Changing the Dart bridge
requires rebuilding the APK; the stock Flet desktop/mobile client does not
contain it. The bridge is only instantiated on Android.

`tool.flet.flutter.pubspec.dependency_overrides.jni = "1.1.0"` overrides the
Flet shell's stale 1.0.0 pin: current Android SharedPreferences bindings require
JNI 1.1. The initial build reproduced that compile failure. Revisit the override
when upgrading Flet. SAF Dart dependencies are explicitly version-pinned in the
local extension's pubspec.

Runtime dependencies include the pinned pure-Python Beancount parser candidates,
Lark, timezone data and Babel's budget formatting support. Official Beancount,
Fava and pip are development-only (reference engines and binary-availability
probe). Android's
`tool.flet.android.extract_packages` extracts `autobean_refactor`,
`beancount_parser`, `lark` and `babel`, which load bundled grammar/locale data
through filesystem paths. Do not remove this setting just because APK compilation succeeds.
`uv run inv check-beancount-apk` checks the actual archive layout and executes
the payload on the host CPython that Flet downloads, of the version pinned in
`tools/engine_build.py`. It reads the APK that `build-android` produces. A host payload
test is not phone testing. See [the Beancount report](beancount-compatibility.md).

Release app sources are precompiled (`compile.app=true`). Flet's packager removes
original `.py` files during compilation even when `cleanup.app=false`; traceback
frames still retain function/file/line information, but source text is absent.
Mobile debug disables app compilation for source-rich diagnostics. Local Flet
storage is excluded from packaging and hot reload. Generated output is ignored.
`uv run inv clean` removes builds and staging/caches, not the canonical icon,
virtual environment, or local Flet user data.

## Version metadata

`[project].version` in `pyproject.toml` is the maintained app version;
`[tool.flet].build_number` is the independent Android version code.
Invoke stages these values for the packaged About display and names development APKs
`textmoney-<version>.apk` and production APKs `textmoney-<version>-<abi>.apk`.
All production APKs of a version use the same project version code.
The Android app ID is `com.pioneer.textmoney`.
Every main screen also shows `v<version> (<build_number>)` beside its title,
using the same source or packaged metadata as Settings → About. The header wraps
on narrow screens.

To see the highest **published stable release** (which may differ from the
checkout's version), run:

```sh
uv run inv version
```

It prints only the version, such as `0.4.9`, without a `v` prefix. It queries all
GitHub release pages using `gh` and compares versions numerically, excluding
drafts and prereleases. GitHub CLI must be installed with access to the repository
(`gh auth login` if needed). Missing releases, access/network failures and invalid
release metadata are errors; the command never falls back to the checkout's
version. It does not modify files, tags or releases.

## Signing and CI

### One-command releases

After committing and pushing the release tooling to `main`, prepare and publish
Android, Linux and Windows together from a clean, synchronized `main` checkout:

```sh
uv run inv release
```

The default is the next patch after the highest published stable version:
`0.3.22` becomes `0.3.23`. Drafts and prereleases do not advance that number.
If the current project version is newer than all published stable versions
(or no stable release exists), it is reused rather than incremented. This keeps
unpublished candidates on the same number after CI failures or code fixes.
Release history is paginated, not limited to the newest 100 entries.
Automatic numbering never advances the minor or major component.

To choose a minor, major or another specific stable version instead:

```sh
uv run inv release --version 0.4.0
uv run inv release --version 1.0.0
```

These are alternative examples, not consecutive steps. `--version X.Y.Z` overrides
automatic selection, and also accepts a prerelease such as `0.5.0-rc1`.
In either mode this is an explicit publication command:
it updates `[project].version` and the Android
build number in `pyproject.toml`, refreshes `uv.lock` (using cached metadata
or the configured package indexes when needed), runs
`uv run inv check`, commits those two files (plus screenshots and the guide's
screenshot version caption when requested),
and pushes `main` to `origin`.
It dispatches the release workflow with the full candidate commit SHA and version,
waits for that exact candidate's run, and reports its result. There is **no final
tag during checks or platform builds**. CI creates the annotated `vX.Y.Z` tag
only after all builds and uploaded artifact digests have been verified.
The coordinator retries only explicit transient GitHub API 502 responses while
running `gh` commands; workflow failures and other command errors still stop it.
The requested version must be newer than **every** published release, including
prereleases. It may equal the
current project version when retrying an unpublished candidate. A new version
increases the Android build number beyond both the current and prior published
release's code, including prereleases; corrected candidates retain the same
version and build number.

### Release notes

Every release page opens with a short summary in user words, replacing GitHub's
list of commits. An AI coding agent drafts it by following
[release-notes](../skills/release-notes/SKILL.md); the release tooling only gathers
the input, runs the agent, validates the result and publishes it.

- **Range.** A prerelease is described since the newest published release of any
  kind. A stable release is described since the newest published stable release,
  with the alpha notes as input, so only the final behaviour appears. A stable
  release that raises the minor or major version also starts with a
  `### Highlights` paragraph drawn from the previous line's stable notes. Without
  a published base the tooling stops; write the notes by hand and use `--notes`.
- **Length.** A prerelease's notes are only a short list of what changed: at most
  six one-sentence bullets, with no testing instructions.
- **Notes are required.** `uv run inv release` stops before changing anything
  unless you choose one of these:
  - `--auto-notes` drafts the notes, prints them and asks
    `Publish vX.Y.Z with these notes? [y/N]`. Add `--yes` to continue without
    asking; without a terminal it stops so you can review the file and rerun.
  - `--notes PATH` uses a file you wrote.
  - `--no-notes` publishes with GitHub's default body.
  - With none of them, an existing `build/release-notes/vX.Y.Z.md` is used if its
    context was gathered at the current commit.
  The three flags exclude each other; `--yes` needs `--auto-notes`.
- **Standalone.** `uv run inv release-notes [--version X] [--prerelease alpha]`
  gathers the context and drafts the notes without releasing. With
  `--context-only` it writes only the context, which is what an agent in an
  interactive session starts from.
- **Agent.** `[tool.textmoney.release_notes] agent` in `pyproject.toml` is the
  headless command; the prompt arrives on stdin and `{output}` is replaced with the
  file receiving the agent's final message. No API keys live in the repository.
- **Files.** `build/release-notes/` (git-ignored) holds `vX.Y.Z-context.md`,
  `vX.Y.Z.md` (the notes) and `vX.Y.Z-body.md` (the exact published body: notes
  plus a **Full Changelog** compare link).
- **Publication.** CI still creates and publishes the release with its default
  body. Once the coordinator has verified the publication it replaces the body with
  `gh release edit`. If that fails, the message names the command to retry. With
  `--resume` the notes are applied after verification, so a release published
  without notes can get them later.

### Temporary selective releases

A release normally publishes Android, Linux and Windows together. To publish a
temporary release for only some platforms, name them with `--platforms`:

```sh
uv run inv release --platforms android
uv run inv release --version 0.5.0 --platforms android,windows
uv run inv release --prerelease rc --platforms linux
```

The quickest way to try a change on a phone is an Android-only alpha, which
builds one APK and skips the Windows tests:

```sh
uv run inv release --version 0.5.0 --prerelease alpha --platforms android
```

`--platforms` accepts `android`, `linux`, `windows`, a comma-separated subset, or
`all`. Omitting it is the same as `all`. The selection is validated before
anything is written, and it controls the whole pipeline: only the selected
platform jobs run in CI, and publication requires exactly the selected
platforms' artifacts, so a partial build still cannot publish a partial release.
The candidate run is named with its selection (`Release v0.5.0 (android) at …`)
so a selective candidate and a full candidate for the same commit stay distinct.

A selective release is a **temporary** release: it is published as a normal
release of its version, and the next release must contain every platform it
shipped. Because a version maps to exactly one tag, a later release of the same
version cannot add the missing platforms; publish a new version instead. A
release that omits Android does not rebuild the APKs, so it does not require a
new Android build number and does not re-check the application ID.

### Prereleases

A release may be an `alpha`, `beta` or `rc` prerelease, published on GitHub as a
prerelease instead of the latest stable release. Write the suffix as
`-alphaN`, `-betaN` or `-rcN` (lowercase, starting at 1), for example
`0.5.0-rc1`. Package names, tags and artifacts keep the suffix
(`textmoney-0.5.0-rc1-arm64-v8a.apk`, `v0.5.0-rc1`), and the Windows
installer's Add/Remove Programs entry uses the numeric base version.

To derive the next stage for an upcoming final release:

```sh
uv run inv release --prerelease rc
uv run inv release --version 0.5.0 --prerelease rc
uv run inv release --version 0.5.0 --prerelease beta
```

Without `--version`, the base is the current project version. With `--version`,
that version is the base and the suffix is counted from published prereleases of
the same base. The first `rc` of `0.5.0` is `0.5.0-rc1`; it becomes
`0.5.0-rc2` after `0.5.0-rc1` is published. Prereleases always sort before their
final release, so `0.5.0-rc2 < 0.5.0`. A prerelease base must not already have a
published final release.

A prerelease does not advance automatic stable numbering, and it is not
selected by `uv run inv version`. To publish the final release after a
prerelease, run `uv run inv release` from a checkout whose project version is
still the prerelease: the prerelease is finalized to its base version
(`0.5.0-rc2` becomes `0.5.0`) instead of jumping to the next patch.
`--resume --prerelease rc` retries the current `rc` candidate.

To regenerate README/user-guide screenshots for the version being released and
include them in the release commit:

```sh
uv run inv release --with-screenshots
uv run inv release --version 0.5.0 --with-screenshots
```

These are alternative examples. The release version is selected once, using
the same automatic/explicit rules above. After preparing version and build
metadata, this option rebuilds the extension-enabled web client, then calls the
existing screenshot task with that exact version (not a separate
`--next-release` lookup). This also handles a reused unpublished version correctly.
Checks run after capture; only screenshots referenced by the README/user guide
and the guide's updated version caption are allowed alongside the version files
in the release commit. Screenshot-only
changes for a reused version are committed and pushed before CI dispatch too.
Unchanged screenshots do not require a separate commit.

The option requires the [screenshot prerequisites](#refresh-documentation-screenshots),
including Flutter/web build tools and Playwright's installed Chromium
(`uv run inv screenshots-setup`), locally. No native platform binaries are built
locally. A build/capture/check failure prevents commit, push and dispatch; any
prepared local changes are left for inspection, not automatically reverted.
`--with-screenshots` cannot be combined with `--resume`, which uses the existing
candidate commit and its screenshots without regenerating them.

The local prerequisites are Git, uv, the locked development dependencies
(`uv run inv setup`), and GitHub CLI authenticated with permission to push
`main` and dispatch/read Actions (`gh auth login`). The publication job creates
the final tag using its existing contents-write permission. The local command does
not compile platform binaries: without `--with-screenshots`, no Flutter, Visual
Studio, Java or Android SDK is needed locally. Branch protection must allow the
release commit push and tag rules must allow CI publication;
the command never bypasses protection or force-pushes. Commit and push any
release notes or application changes before running it.
The `android-production` environment must allow deployments from the exact
`main` branch: candidate workflows are dispatched with `--ref main`, not a final
release tag. A tag-only `v*` policy rejects the Android job before any steps run.
Configure this rule explicitly in repository settings while retaining the
intended reviewer rules; the release command does not change environment protection.

The [release workflow](../.github/workflows/release.yml) runs:

1. Exact candidate/version/commit and increasing Android build-number validation.
   The workflow is manually dispatched, not triggered by a tag push; its run
   title records the version, the platform selection when it is not every
   platform, and the full source SHA. Every build checks out that
   SHA, even if `main` advances after dispatch. The candidate must belong to `main`.
2. Format, lint, Pyright and tests on Linux Python 3.13/3.14, and on Windows
   Python 3.13 when Windows is selected, plus the existing Beancount
   compatibility checks. A release without Windows relies on the
   [CI workflow](../.github/workflows/ci.yml), which tests Windows on every push.
3. Parallel builds from that same commit, for the selected platforms only. The
   Android build starts alongside step 2, so a failing check still leaves its
   signed APKs among the run's artifacts, unpublished; the other builds follow
   the checks.
   - Production-signed standalone Android APKs on Ubuntu, one each for
     `arm64-v8a`, `armeabi-v7a` and `x86_64` (an alpha builds `arm64-v8a`
     only), using only the protected
     `android-production` environment's existing signing secrets. Gradle fetches
     Maven Central artifacts from Google's mirror there, because Maven Central
     rate-limits shared runners.
   - Linux x86_64 AppImage on Ubuntu 24.04, with structure and isolated Xvfb
     startup checks.
   - Windows x64 per-user EXE installer on `windows-2022`, with install,
     same-version reinstall, responsive-window startup and uninstall checks.
4. A publication job with release-write permission, only after the checks and
   every selected platform job succeed. It creates a draft, uploads the selected binaries and
   `SHA256SUMS`, checks GitHub's uploaded SHA-256 digests, creates the final
   annotated tag at the candidate SHA, then publishes the complete release as
   latest. The draft's target is the full candidate SHA, never a moving branch.
   Existing assets and final tags are never replaced. A failed
   build cannot publish a partial release; an upload/verification failure
   leaves any created draft unpublished.
   Draft metadata is resolved through GitHub CLI and then read by numeric release
   ID: GitHub's release-by-tag API can return 404 while the release is still a draft.

Expected downloads are:

- `textmoney-X.Y.Z-arm64-v8a.apk`
- `textmoney-X.Y.Z-armeabi-v7a.apk`
- `textmoney-X.Y.Z-x86_64.apk`
  (alphas publish only the `arm64-v8a` APK of these three)
- `TextMoney-X.Y.Z-x86_64.AppImage`
- `TextMoney-X.Y.Z-windows-x64-setup.exe`
- `SHA256SUMS`, covering every published binary of the selected platforms.

No universal APK is published, so Obtainium's architecture filtering can narrow
the APK list to one matching download. Each APK installs independently; these are
not split-install bundles. macOS, iOS, web and Android AAB are not
part of this release command. Native build tasks remain available separately.
GitHub environment approval rules still apply, so the command may wait for
maintainer approval rather than bypassing it.
Release workflows share a concurrency group so different versions cannot race
to publish as latest. Do not queue several releases at once: GitHub may replace
an older pending run with a newer pending run.

After a candidate's CI/network failure, inspect Actions. To retry failed jobs
without changing code, or reconnect to a run still in progress:

```sh
uv run inv release --resume
```

Without `--version`, resume uses the current project version, even if publication
has already finished; it never selects the next patch. An explicit
`--version X.Y.Z --resume` is also supported.
Resume requires the matching candidate commit at synchronized `main`. It does
not increment versions, create another commit/tag, or push. It watches the exact
existing run and reruns failed jobs if the run has completed unsuccessfully.
Successful jobs/artifacts are retained. A draft can resume uploading only when
its target SHA and existing asset digests match. If publication already completed
but the client lost its connection, resume verifies the published assets and tag
instead of rebuilding an already published version.

If code or workflow changes are needed, commit and push those fixes, then run:

```sh
uv run inv release
```

Automatic selection reuses the **same unpublished version**, without `--resume`;
an explicit `--version X.Y.Z` can still select it. This runs local checks
and dispatches a fresh candidate from the corrected commit, without another
version/build-number change or release commit. The previous run must have finished
or been cancelled first. Successful binaries from an older candidate are not mixed
with the corrected source: the new candidate rebuilds every platform.

An interrupted publication may leave an unpublished draft. Resume that exact
candidate first. If it must be replaced with corrected code, inspect and explicitly
delete **only the unpublished draft** before starting the corrected candidate;
the tool never deletes drafts or overwrites assets automatically. If a final tag
already exists, it is retained: resume that publication rather than moving its tag.
Published releases always require a new version for subsequent changes.
Old gaps in release numbering are historical; this does not rewrite existing tags.

Failures before the push leave local edits, commits or tags intact for explicit
inspection; there is no automatic reset, deletion or rollback. If the version
commit push failed, inspect/push it explicitly. If dispatch failed before a run
was created, repeat the same-version command after inspecting Actions; if a run
already exists, use `--resume`. Do not choose a new version merely to recover
from failed checks, builds, or dispatch/network problems.

If lock refresh fails before the release commit, inspect the prepared version
changes in `pyproject.toml` and `uv.lock` and restore them to the clean checkout
before retrying. Do not discard other work in those files. A deliberately offline
uv configuration requires cached metadata for every supported platform.

CI compilation/startup checks are not physical-device certification or a full
interactive GUI test. Test install/update, folder selection, journal CRUD,
conflicts and backups on disposable data on the actual target OS. The v0.3.10
Windows CI run passed the native installer build and complete install/reinstall,
responsive-window startup, uninstall and data-preservation smoke test. This is
packaging/startup validation, not a full interactive Windows GUI test.

### Windows installer

For a local Windows build, install Visual Studio 2022 with **Desktop development
with C++**, its recommended Windows SDK/CMake components, and Inno Setup 6.
Enable Windows Developer Mode for Flutter plugin symlinks. VS Code is optional
and does not provide the native compiler. Flet downloads its required Flutter
SDK; Android Studio, Android SDK and Java are not required for this target.

```sh
uv run inv setup
uv run inv check
uv run inv build-windows-installer
```

The installer includes the full Flet bundle and app-local Visual C++ runtime
DLLs taken from the installed Visual Studio redistributable directory. It uses
the stable bundle ID as its installer identity and derives its version/publisher
from `pyproject.toml`. Both the app and installer icons use the transparent,
tightly framed Windows derivative staged from `assets/icon.png`, not a separately
maintained icon source. It installs under
`%LOCALAPPDATA%\Programs\TextMoney`, without elevation, and registers a Start
Menu shortcut, an optional desktop shortcut and an uninstaller. The package
targets x64-compatible Windows 10 1809+ systems; Windows ARM emulation and older
Windows versions are not validated.

Uninstall removes installer-managed application files, not the selected
journal/backups or `%APPDATA%\textmoney` preferences. Keep financial data outside
the application installation directory. The CI-only
`uv run inv smoke-windows-installer` task uses a disposable install directory and
synthetic journal/preferences; it checks a same-version reinstall, not an upgrade
from an older released installer. It is restricted to disposable GitHub runners
because Inno Setup registers the normal application identity.
It checks a responsive window, not rendered controls or the interactive Finish-page
launch checkbox (silent installation skips that launch). In v0.3.11 a user reported
a blank window when launching from the installer, while a subsequent Start Menu
launch worked normally. The cause is not established; if this occurs, close the app
and reopen it from the Start Menu. Installer-first-launch verification remains manual.
The smoke test waits for the uninstaller's entire process tree using
[PowerShell `Start-Process -Wait`](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.management/start-process?view=powershell-5.1#notes)
before checking removal/data preservation and cleaning the temporary directory.
Waiting only for the original process, or for the app executable to disappear,
does not guarantee that Inno Setup's child has finished writing its log.

The initial installer is **unsigned**. Android signing keys cannot sign Windows
executables. Windows may show unknown-publisher/SmartScreen warnings; trusted
Windows signing requires a separate certificate/signing service and CI setup.
Users do not need Python, uv, Flutter or Visual Studio to run the installed app.
For local cross-platform static analysis, use
`uv run inv typecheck --platform Windows` (or `All`); it does not emulate a Windows build.
`uv run inv check` already type-checks Linux, Windows and macOS.

### One-time setup helper

Run `uv run inv setup-android-release` in an interactive terminal to check Java
(17+), keytool, Android Build Tools, GitHub authentication, and the existing
production keystore. It privately prompts for both passwords, checks the pinned
certificate and verifies private-key access without modifying the keystore.
No key is generated. Use `--keystore /path/to/existing.jks` for another location.
The default is `~/.local/share/pioneer-signing/android-release.jks`.

To upload signing secrets, first create the `android-production` GitHub environment
and configure its reviewers and an exact `main` branch deployment rule in
repository settings. Existing release-tag rules may remain, but are not enough
for the candidate workflow.
Then run:

```sh
uv run inv setup-android-release --upload-secrets
```

The helper checks that the environment exists and asks you to type `UPLOAD`
before replacing its three signing secrets. Passwords and the encoded keystore
are passed through stdin/environment, never command arguments or generated files.
Uploads are not atomic: if a later upload fails, earlier secrets may already
have changed; rerun the command to complete setup. The helper does not configure
environment protection, install tools, change system Java, build, or publish.

If tools are missing, install them yourself in a console. On Manjaro:

```sh
sudo pacman -S --needed jdk17-openjdk github-cli
archlinux-java status
sudo archlinux-java set java-17-openjdk
java -version
gh auth login
```

Install missing Android SDK Build Tools using the SDK manager and set
`ANDROID_HOME` to your SDK directory. Keep an encrypted offline backup of your
existing key and passwords before configuring release signing.

### Build and release

Android builds without a configured upload key use a debug key and cannot go to
Google Play. `uv run inv build-android` deliberately ignores configured
production-signing variables and continues to produce a development APK.
`uv run inv build-android-release --tag vX.Y.Z` is the separate, fail-closed
production task. It builds all three ABIs, or only `arm64-v8a` for an alpha
version, sequentially with Flet's supported
`--arch <abi>` option and collects them as `dist/android/textmoney-X.Y.Z-<abi>.apk`.
Flet clears `build/apk/` on each build, so completed release APKs live outside it.
Separate single-ABI builds preserve the exact project version code; Flutter's
`--split-per-abi` would add ABI-specific version-code offsets.
Release builds retry only Maven/Gradle HTTP 429 rate-limit failures with backoff;
other build and verification errors fail immediately.
It requires `FLET_ANDROID_SIGNING_KEY_STORE`,
`FLET_ANDROID_SIGNING_KEY_ALIAS`, `FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD`,
and `FLET_ANDROID_SIGNING_KEY_PASSWORD`; the alias must be `android-release`.
The task checks that the project version matches the requested release tag name
(the final tag need not exist yet, and a prerelease version keeps its
`-alphaN`/`-betaN`/`-rcN` suffix) and requires the Android version code
to exceed the code in the latest prior published GitHub Release, including
prereleases. It then verifies
each APK's signature, pinned certificate SHA-256, application ID, version name/code,
architecture-specific filename, nonzero size, sole native ABI and presence of the
Flutter app, engine and Python runtime. It never falls back to debug signing.

The approved production certificate fingerprint is pinned in
`[tool.textmoney.android_release]` in pyproject.toml. Keep the existing JKS file
and an encrypted offline backup; never commit it, encode it into logs, or place
passwords in repository files. In Bash, configure local signing without putting
passwords in command history:

```sh
export FLET_ANDROID_SIGNING_KEY_STORE="$HOME/.local/share/pioneer-signing/android-release.jks"
export FLET_ANDROID_SIGNING_KEY_ALIAS=android-release
read -r -s -p "Keystore password: " FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD
printf '\n'
read -r -s -p "Key password: " FLET_ANDROID_SIGNING_KEY_PASSWORD
printf '\n'
export FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD FLET_ANDROID_SIGNING_KEY_PASSWORD
uv run inv build-android-release --tag vX.Y.Z
unset FLET_ANDROID_SIGNING_KEY_STORE FLET_ANDROID_SIGNING_KEY_ALIAS
unset FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD FLET_ANDROID_SIGNING_KEY_PASSWORD
```

The release task also needs `gh` authenticated to
`pioneer/textmoney` and Android SDK Build Tools (`apksigner` and `aapt`).
Requires JDK 17.

The unified `release.yml` workflow is dispatched from `main` with an exact
candidate SHA and version; pushing a tag does not trigger it. It checks the
candidate, project and release version before accessing signing secrets, and
verifies the APKs before handing them to the final all-platform publication
job. Configure the GitHub `android-production` environment with the intended
required reviewers and allow the exact `main` branch under its deployment
branch/tag rules. Do not remove protection or allow all branches; existing
release-tag rules may remain. Add environment secrets
`ANDROID_KEYSTORE_BASE64` (base64-encoded existing JKS),
`ANDROID_KEYSTORE_PASSWORD`, and `ANDROID_KEY_PASSWORD`. The workflow creates a
mode-0600 temporary keystore and removes it after the build. The pinned
certificate check remains the trust anchor even if the secret is replaced.

Releases retain the existing production certificate so installed TextMoney APKs
can update in place. The former application's different ID is not update-compatible.
A successful build does not substitute for
install/update testing on a physical Android device.

Physical-device release checklist:

1. Back up and verify the journal; use a disposable journal copy for testing.
2. Choose the APK matching the device's supported ABI (`adb shell getprop
  ro.product.cpu.abilist`), install it, confirm the app ID/version and select the
  external test journal folder. ARM64 is appropriate for most modern phones.
3. Create or edit only disposable test data, then close/reopen and confirm it
  persists in the selected external folder.
4. Install the next production APK over it (for example, `adb install -r
  dist/android/textmoney-X.Y.Z-arm64-v8a.apk` for an ARM64 device) and confirm Android updates the existing app
  without uninstalling, the test data remains, and the app reports the new
  version. In Obtainium, enable "Attempt to filter APKs by CPU architecture
  if possible". The first TextMoney installation needs a fresh SAF grant;
  updates must retain that grant.

`build-ios` may produce only an unsigned archive without configured
certificates/profiles; an installable/exportable IPA needs matching signing.
macOS local builds are ad-hoc signed; public distribution normally needs Developer
ID signing and notarization. Configure platform metadata in pyproject.toml, but
keep passwords, key files, and credentials in external stores or CI secrets.

Push/PR CI runs format-check, lint, Pyright, and pytest on Linux, Windows, and
macOS with Python 3.13, plus Linux with Python 3.14. Manual
workflow dispatch adds web, APK/AAB, Linux, Windows, macOS, and unsigned iOS
simulator builds on the proper runners. It does not publish or install signing
secrets. Only the Android job in the unified release workflow receives production signing
secrets. A green simulator job does not certify a
physical device or store release.

References: [Flet publishing](https://flet.dev/docs/publish/),
[Android](https://flet.dev/docs/publish/android),
[iOS](https://flet.dev/docs/publish/ios),
[Linux](https://flet.dev/docs/publish/linux),
[Windows](https://flet.dev/docs/publish/windows),
[macOS](https://flet.dev/docs/publish/macos).
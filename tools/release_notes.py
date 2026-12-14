"""Release notes: gather context, run a configurable coding agent, validate, render.

The repository holds no AI keys. A headless agent command from ``pyproject.toml``
drafts the notes by following ``skills/release-notes/SKILL.md``; this module only
prepares its input, checks its output and writes the exact release body.
"""

import re
import subprocess
import tomllib
from pathlib import Path

from tools import release
from tools.release import ReleaseSummary

NOTES_DIR = Path("build/release-notes")
HEADINGS = ("Highlights", "New", "Improved", "Fixed")
AGENT_TIMEOUT_SECONDS = 900
PRERELEASE_LIMIT = 800
PRERELEASE_BULLETS = 6
STABLE_LIMIT = 8000
SETTING = "[tool.textmoney.release_notes] agent"
OUTPUT_PLACEHOLDER = "{output}"
CLOSING_KEYWORD = re.compile(
    r"\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\b\s*:?\s*#\d+", re.IGNORECASE
)
PROVENANCE = re.compile(r"generated (with|by)|co-authored-by", re.IGNORECASE)
RELEASE_COMMIT = re.compile(r"Release v\S+")
RECORD_END = "\x1e"
FIELD_END = "\x1f"
HEAD_LINE = re.compile(r"^Head: (\S+)$", re.MULTILINE)


def notes_file(root: Path, version: str) -> Path:
    return root / NOTES_DIR / f"v{version}.md"


def context_file(root: Path, version: str) -> Path:
    return root / NOTES_DIR / f"v{version}-context.md"


def body_file(root: Path, version: str) -> Path:
    return root / NOTES_DIR / f"v{version}-body.md"


def published_versions(releases: list[ReleaseSummary]) -> list[tuple[release.Version, str]]:
    return [
        (release.parse_version(item["tagName"].removeprefix("v")), item["tagName"])
        for item in releases
        if not item["isDraft"]
    ]


def notes_base(version: str, releases: list[ReleaseSummary]) -> str:
    """Return the tag the notes of ``version`` start after.

    A prerelease starts after the newest published release of any kind; a stable
    release starts after the newest published stable release.
    """
    requested = release.parse_version(version)
    candidates = [
        (parsed, tag)
        for parsed, tag in published_versions(releases)
        if parsed < requested and (requested.prerelease or not parsed.prerelease)
    ]
    if not candidates:
        raise RuntimeError(
            f"No published release precedes v{version}, so there is nothing to compare "
            "against. Write the notes by hand and pass them with --notes."
        )
    return max(candidates, key=lambda item: item[0])[1]


def raises_line(version: str, base_tag: str) -> bool:
    """Whether a stable release raises the major or minor version over its base."""
    requested = release.parse_version(version)
    if requested.prerelease:
        return False
    base = release.parse_version(base_tag.removeprefix("v"))
    return (requested.major, requested.minor) > (base.major, base.minor)


def kind_label(version: str) -> str:
    parsed = release.parse_version(version)
    if not parsed.prerelease:
        return "stable"
    return next(name for name, stage in release.STAGES.items() if stage == parsed.stage)


def published_body(root: Path, repo: str, tag: str) -> str:
    return release.run(
        root, "gh", "release", "view", tag, "--repo", repo, "--json", "body", "--jq", ".body"
    )


def commit_sections(root: Path, base_tag: str) -> list[str]:
    log = release.run(
        root,
        "git",
        "log",
        "--no-merges",
        "--reverse",
        f"--format=%H{FIELD_END}%s{FIELD_END}%b{RECORD_END}",
        f"{base_tag}..HEAD",
    )
    sections: list[str] = []
    for record in log.split(RECORD_END):
        if not record.strip():
            continue
        sha, subject, body = (record.strip("\n").split(FIELD_END) + ["", ""])[:3]
        if RELEASE_COMMIT.fullmatch(subject):
            continue
        body_lines = [
            line for line in body.strip().splitlines() if not line.lower().startswith("co-authored")
        ]
        files = release.run(root, "git", "show", "--stat", "--format=", sha)
        section = [f"### {subject}", f"Commit: {sha}"]
        if body_lines:
            section += ["", *body_lines]
        if files:
            section += ["", "Files:", "```", files, "```"]
        sections.append("\n".join(section))
    return sections


def changed_strings(root: Path, base_tag: str) -> list[str]:
    diff = release.run(
        root, "git", "diff", "-U0", f"{base_tag}..HEAD", "--", "locales/messages.pot"
    )
    return [
        line
        for line in diff.splitlines()
        if line[:7] in {"+msgid ", "-msgid "} and line[1:] != 'msgid ""'
    ]


def gather_context(root: Path, repo: str, version: str, releases: list[ReleaseSummary]) -> Path:
    """Write everything the agent needs to describe the range, and return its path."""
    base_tag = notes_base(version, releases)
    tag = f"v{version}"
    requested = release.parse_version(version)
    highlights = raises_line(version, base_tag)
    lines = [
        f"# Release notes context for {tag}",
        "",
        f"Version: {version}",
        f"Kind: {kind_label(version)}",
        f"Base: {base_tag}",
        f"Head: {release.run(root, 'git', 'rev-parse', 'HEAD')}",
        f"Compare: https://github.com/{repo}/compare/{base_tag}...{tag}",
        f"Highlights: {'yes' if highlights else 'no'}",
        "",
        "## Commits",
        "",
        *("\n\n".join(commit_sections(root, base_tag)).splitlines() or ["(none)"]),
        "",
        "## Changed UI strings",
        "",
        *(changed_strings(root, base_tag) or ["(none)"]),
    ]
    published = published_versions(releases)
    base = release.parse_version(base_tag.removeprefix("v"))
    if not requested.prerelease:
        earlier = sorted(
            (parsed, tag_name)
            for parsed, tag_name in published
            if parsed.prerelease and base < parsed < requested
        )
        lines += ["", "## Notes already published for this range"]
        for _, tag_name in earlier:
            lines += ["", f"### {tag_name}", "", published_body(root, repo, tag_name)]
        if not earlier:
            lines += ["", "(none)"]
    if highlights:
        line = sorted(
            (parsed, tag_name)
            for parsed, tag_name in published
            if not parsed.prerelease and parsed[:2] >= (base.major, base.minor) and parsed <= base
        )
        lines += ["", "## Previous line"]
        for _, tag_name in line:
            lines += ["", f"### {tag_name}", "", published_body(root, repo, tag_name)]
    path = context_file(root, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


def agent_command(root: Path, output: Path) -> list[str]:
    """Return the configured agent command with the output file substituted."""
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        command = project["tool"]["textmoney"]["release_notes"]["agent"]
    except (OSError, KeyError, tomllib.TOMLDecodeError) as exc:
        raise RuntimeError(f"Configure {SETTING} in pyproject.toml.") from exc
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(item, str) and item for item in command)
        or sum(item.count(OUTPUT_PLACEHOLDER) for item in command) != 1
    ):
        raise RuntimeError(
            f"{SETTING} must be a non-empty list of strings containing exactly one "
            f"{OUTPUT_PLACEHOLDER} placeholder."
        )
    return [item.replace(OUTPUT_PLACEHOLDER, str(output)) for item in command]


def draft_notes(root: Path, version: str, context: Path) -> Path:
    """Run the configured agent on the prepared context and write validated notes."""
    output = root / NOTES_DIR / f"v{version}-draft.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    command = agent_command(root, output)
    prompt = (
        f"Draft the release notes for TextMoney v{version}. "
        "Follow skills/release-notes/SKILL.md exactly. "
        f"The prepared context is in {context.relative_to(root).as_posix()}. "
        "Do not modify any file. Reply with only the notes in Markdown."
    )
    release.announce(f"Drafting the release notes of v{version} with {command[0]}...")
    try:
        subprocess.run(
            command,
            cwd=root,
            input=prompt,
            text=True,
            check=True,
            timeout=AGENT_TIMEOUT_SECONDS,
        )
    except OSError as exc:
        raise RuntimeError(f"Could not start the agent from {SETTING}: {exc}") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"The agent from {SETTING} exited with status {exc.returncode}; no notes were written."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"The agent from {SETTING} did not finish within {AGENT_TIMEOUT_SECONDS} seconds."
        ) from exc
    text = output.read_text(encoding="utf-8") if output.is_file() else ""
    if not text.strip():
        raise RuntimeError(f"The agent from {SETTING} produced no notes in {output}.")
    path = notes_file(root, version)
    path.write_text(validate_notes(text, prerelease=release.is_prerelease(version)) + "\n", "utf-8")
    return path


def validate_notes(text: str, *, prerelease: bool) -> str:
    """Return the stripped notes, or raise with the first reason they cannot be published."""
    notes = text.strip()
    if not notes:
        raise RuntimeError("The release notes are empty.")
    if notes.startswith("```"):
        raise RuntimeError("The release notes must be plain Markdown, not a code block.")
    if not any(line.startswith("- ") for line in notes.splitlines()):
        raise RuntimeError("The release notes need at least one '- ' bullet.")
    allowed = [heading for heading in HEADINGS if not (prerelease and heading == "Highlights")]
    for line in notes.splitlines():
        if line.startswith("#") and line not in {f"### {heading}" for heading in allowed}:
            raise RuntimeError(
                f"Unexpected heading {line!r}; use only "
                + ", ".join(f"'### {heading}'" for heading in allowed)
                + "."
            )
    if CLOSING_KEYWORD.search(notes):
        raise RuntimeError("The release notes must not put a closing keyword before an issue.")
    if PROVENANCE.search(notes):
        raise RuntimeError("The release notes must not contain generated-with or co-author lines.")
    bullets = sum(line.startswith("- ") for line in notes.splitlines())
    if prerelease and bullets > PRERELEASE_BULLETS:
        raise RuntimeError(
            f"The release notes have {bullets} bullets; a prerelease allows {PRERELEASE_BULLETS}."
        )
    limit = PRERELEASE_LIMIT if prerelease else STABLE_LIMIT
    if len(notes) > limit:
        raise RuntimeError(f"The release notes are {len(notes)} characters; the limit is {limit}.")
    return notes


def context_head(path: Path) -> str:
    """Return the commit a context file was gathered at, or an empty string."""
    if not path.is_file():
        return ""
    match = HEAD_LINE.search(path.read_text(encoding="utf-8"))
    return match[1] if match else ""


def render_body(notes: str, repo: str, base_tag: str, tag: str) -> str:
    link = f"https://github.com/{repo}/compare/{base_tag}...{tag}"
    return f"{notes.strip()}\n\n**Full Changelog**: {link}\n"


def missing_notes_message(version: str, *, stale: bool) -> str:
    reason = (
        f"The notes in {NOTES_DIR / f'v{version}.md'} were written for another commit."
        if stale
        else f"There are no release notes for v{version}."
    )
    return (
        f"{reason} Use --auto-notes to draft them with the configured agent, --notes PATH to "
        "use a file, or write them by following skills/release-notes/SKILL.md "
        "(uv run inv release-notes --context-only prepares the input). "
        "--no-notes publishes with GitHub's default body."
    )


def prepare_notes(
    root: Path,
    repo: str,
    version: str,
    releases: list[ReleaseSummary],
    *,
    mode: str,
    path: Path | None = None,
    assume_yes: bool = False,
    interactive: bool,
    check_head: bool = True,
) -> Path | None:
    """Resolve the notes for a release and write its body file; None skips notes.

    ``mode`` is ``default`` (a fresh notes file), ``auto`` (draft with the agent and ask
    for approval), ``path`` (use ``path``) or ``none``.
    """
    tag = f"v{version}"
    if mode == "none":
        print(f"Warning: publishing {tag} without release notes.", flush=True)
        return None
    prerelease = release.is_prerelease(version)
    base_tag = notes_base(version, releases)
    if mode == "auto":
        context = gather_context(root, repo, version, releases)
        written = draft_notes(root, version, context)
        text = written.read_text(encoding="utf-8")
        print(f"\n{text}\n", flush=True)
        if not assume_yes:
            if not interactive:
                raise RuntimeError(
                    f"Notes written to {written}; review them and run release again, or pass --yes."
                )
            answer = input(f"Publish {tag} with these notes? [y/N] ").strip().lower()
            if answer not in {"y", "yes"}:
                raise RuntimeError(f"Stopped before releasing. The notes are in {written}.")
    elif mode == "path":
        if path is None or not path.is_file():
            raise RuntimeError(f"The notes file {path} does not exist.")
        text = path.read_text(encoding="utf-8")
    else:
        written = notes_file(root, version)
        if not written.is_file():
            raise RuntimeError(missing_notes_message(version, stale=False))
        if check_head:
            head = release.run(root, "git", "rev-parse", "HEAD")
            if context_head(context_file(root, version)) != head:
                raise RuntimeError(missing_notes_message(version, stale=True))
        text = written.read_text(encoding="utf-8")
    notes = validate_notes(text, prerelease=prerelease)
    body = body_file(root, version)
    body.parent.mkdir(parents=True, exist_ok=True)
    body.write_text(render_body(notes, repo, base_tag, tag), encoding="utf-8")
    return body

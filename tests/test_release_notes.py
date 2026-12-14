import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tools import release, release_notes

REPO = "pioneer/textmoney"
HEAD = "c" * 40
GOOD_ALPHA = (
    "### New\n- Pin a category to the top of the picker.\n\n### Fixed\n- The total is correct."
)
GOOD_STABLE = (
    "### Highlights\nCategories are easier to reach.\n\n"
    "### New\n- Pin a category to the top of the picker.\n\n### Fixed\n- The total is correct."
)


def summary(tag: str, *, draft: bool = False) -> release.ReleaseSummary:
    return {"tagName": tag, "isDraft": draft, "isPrerelease": "-" in tag}


def history(*tags: str) -> list[release.ReleaseSummary]:
    return [summary(tag) for tag in tags]


@pytest.mark.parametrize(
    "version,tags,expected",
    [
        ("0.4.34-alpha3", ("v0.4.33", "v0.4.34-alpha1", "v0.4.34-alpha2"), "v0.4.34-alpha2"),
        ("0.4.34-alpha1", ("v0.4.32", "v0.4.33"), "v0.4.33"),
        ("0.4.34", ("v0.4.33", "v0.4.34-alpha1", "v0.4.34-alpha2"), "v0.4.33"),
        ("0.4.34-alpha2", ("v0.4.33", "v0.4.34-alpha1", "v0.4.34-alpha3"), "v0.4.34-alpha1"),
        ("0.4.34-alpha2", ("v0.4.34-alpha1", "v0.4.34-alpha2", "v0.4.35"), "v0.4.34-alpha1"),
        ("0.4.34", ("v0.4.33", "v0.4.34-alpha1", "v0.4.35"), "v0.4.33"),
    ],
)
def test_notes_base_follows_the_range_rules(
    version: str, tags: tuple[str, ...], expected: str
) -> None:
    assert release_notes.notes_base(version, history(*tags)) == expected


def test_notes_base_ignores_drafts() -> None:
    releases = [*history("v0.4.33"), summary("v0.4.34-alpha1", draft=True)]
    assert release_notes.notes_base("0.4.34-alpha2", releases) == "v0.4.33"


@pytest.mark.parametrize("version", ["0.4.34", "0.4.34-alpha1"])
def test_notes_base_without_a_published_base_asks_for_manual_notes(version: str) -> None:
    with pytest.raises(RuntimeError, match="--notes"):
        release_notes.notes_base(version, [summary("v0.4.33", draft=True)])


@pytest.mark.parametrize(
    "version,base,expected",
    [
        ("0.5.0", "v0.4.33", True),
        ("1.0.0", "v0.9.2", True),
        ("0.4.34", "v0.4.33", False),
        ("0.5.0-alpha1", "v0.4.33", False),
        ("0.5.0-rc1", "v0.4.33", False),
    ],
)
def test_raises_line_applies_to_stable_minor_and_major_bumps(
    version: str, base: str, expected: bool
) -> None:
    assert release_notes.raises_line(version, base) is expected


def sep(*fields: str) -> str:
    return release_notes.FIELD_END.join(fields) + release_notes.RECORD_END


def fake_git(
    root: Path, log: str, pot: str = "", bodies: dict[str, str] | None = None
) -> MagicMock:
    bodies = bodies or {}

    def run(directory: Path, *args: str) -> str:
        assert directory == root
        command = " ".join(args)
        if command == "git rev-parse HEAD":
            return HEAD
        if args[:2] == ("git", "log"):
            return log
        if args[:2] == ("git", "show"):
            return f" file-{args[-1][:2]}.py | 2 +-"
        if args[:2] == ("git", "diff"):
            return pot
        if args[:3] == ("gh", "release", "view"):
            return bodies[args[3]]
        raise AssertionError(command)

    return MagicMock(side_effect=run)


def test_context_drops_release_commits_and_lists_changed_strings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = sep("a" * 40, "Pin categories", "Pinned ones come first.\n\nCo-Authored-By: Someone")
    log += sep("b" * 40, "Release v0.4.34-alpha1", "")
    pot = '+msgid "Pin"\n-msgid "Old"\n+msgid ""\n context\n+msgstr "x"\n'
    run = fake_git(tmp_path, log, pot)
    monkeypatch.setattr(release, "run", run)
    path = release_notes.gather_context(
        tmp_path, REPO, "0.4.34-alpha2", history("v0.4.33", "v0.4.34-alpha1")
    )
    text = path.read_text(encoding="utf-8")
    assert path == tmp_path / "build/release-notes/v0.4.34-alpha2-context.md"
    assert "Kind: alpha" in text and "Base: v0.4.34-alpha1" in text
    assert f"Head: {HEAD}" in text and "Highlights: no" in text
    assert f"Compare: https://github.com/{REPO}/compare/v0.4.34-alpha1...v0.4.34-alpha2" in text
    assert "### Pin categories" in text and "Pinned ones come first." in text
    assert "Co-Authored" not in text and "Release v0.4.34-alpha1" not in text
    assert '+msgid "Pin"' in text and '-msgid "Old"' in text
    assert 'msgid ""' not in text and "msgstr" not in text
    assert release_notes.context_head(path) == HEAD
    assert "Previous line" not in text and "already published" not in text


def test_stable_context_includes_only_in_range_prerelease_notes_oldest_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bodies = {"v0.4.34-alpha1": "first notes", "v0.4.34-alpha2": "second notes"}
    run = fake_git(tmp_path, "", bodies=bodies)
    monkeypatch.setattr(release, "run", run)
    releases = history(
        "v0.4.32-alpha1", "v0.4.33", "v0.4.34-alpha2", "v0.4.34-alpha1", "v0.4.35-alpha1"
    )
    path = release_notes.gather_context(tmp_path, REPO, "0.4.34", releases)
    text = path.read_text(encoding="utf-8")
    assert text.index("first notes") < text.index("second notes")
    assert "v0.4.32-alpha1" not in text and "v0.4.35-alpha1" not in text
    assert "Highlights: no" in text and "Previous line" not in text


def test_a_line_bump_adds_highlights_from_the_previous_stable_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bodies = {"v0.4.0": "line start", "v0.4.33": "line end", "v0.5.0-alpha1": "alpha"}
    run = fake_git(tmp_path, "", bodies=bodies)
    monkeypatch.setattr(release, "run", run)
    releases = history("v0.3.9", "v0.4.0", "v0.4.33", "v0.5.0-alpha1")
    text = release_notes.gather_context(tmp_path, REPO, "0.5.0", releases).read_text("utf-8")
    assert "Highlights: yes" in text
    previous = text[text.index("## Previous line") :]
    assert previous.index("line start") < previous.index("line end")
    assert "v0.3.9" not in previous
    assert "alpha" in text[: text.index("## Previous line")]


def write_settings(root: Path, agent: str) -> None:
    (root / "pyproject.toml").write_text(
        f"[tool.textmoney.release_notes]\nagent = {agent}\n", encoding="utf-8"
    )


def test_agent_command_substitutes_the_output_file(tmp_path: Path) -> None:
    write_settings(tmp_path, '["agent", "--out", "{output}", "-"]')
    assert release_notes.agent_command(tmp_path, tmp_path / "x.md") == [
        "agent",
        "--out",
        str(tmp_path / "x.md"),
        "-",
    ]


@pytest.mark.parametrize(
    "agent",
    [
        '["agent", "-"]',
        '["agent", "{output}", "{output}"]',
        '"agent {output}"',
        "[]",
        '["", "{output}"]',
    ],
)
def test_agent_command_rejects_invalid_settings(tmp_path: Path, agent: str) -> None:
    write_settings(tmp_path, agent)
    with pytest.raises(RuntimeError, match="release_notes"):
        release_notes.agent_command(tmp_path, tmp_path / "x.md")


def test_agent_command_requires_the_setting(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Configure"):
        release_notes.agent_command(tmp_path, tmp_path / "x.md")


@pytest.mark.parametrize("prerelease", [True, False])
def test_validate_accepts_good_notes(prerelease: bool) -> None:
    text = GOOD_ALPHA if prerelease else GOOD_STABLE
    assert release_notes.validate_notes(f"\n{text}\n\n", prerelease=prerelease) == text


@pytest.mark.parametrize(
    "text,prerelease,message",
    [
        ("  \n", True, "empty"),
        ("### New\nNothing here.", True, "bullet"),
        ("### Changes\n- Something.", True, "heading"),
        ("# New\n- Something.", True, "heading"),
        ("### What to try on the phone\n- Check it.", True, "heading"),
        ("### What to try on the phone\n- Check it.", False, "heading"),
        ("### New\n" + "- A change.\n" * 7, True, "7 bullets"),
        (GOOD_STABLE, True, "Highlights"),
        ("### Fixed\n- Fixes #12", True, "closing keyword"),
        ("### Fixed\n- Closes: #3", True, "closing keyword"),
        ("### Fixed\n- resolved #3", False, "closing keyword"),
        ("### New\n- A thing.\n\nGenerated with a tool", True, "generated"),
        ("### New\n- A thing.\n\nCo-Authored-By: Someone", True, "generated"),
        ("```\n### New\n- A thing.\n```", True, "code block"),
        ("### New\n- " + "x" * 800, True, "limit"),
        ("### New\n- " + "x" * 8000, False, "limit"),
    ],
)
def test_validate_rejects_unpublishable_notes(text: str, prerelease: bool, message: str) -> None:
    with pytest.raises(RuntimeError, match=message):
        release_notes.validate_notes(text, prerelease=prerelease)


def test_validate_allows_plain_issue_references_and_long_stable_notes() -> None:
    assert release_notes.validate_notes("### New\n- Splits (#12) look better.", prerelease=True)
    long_stable = "### New\n- " + "x" * 3000
    assert release_notes.validate_notes(long_stable, prerelease=False) == long_stable


def drafting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, output: str | None, **failure: object
) -> MagicMock:
    write_settings(tmp_path, '["agent", "--out", "{output}", "-"]')
    context = tmp_path / "build/release-notes/v0.4.34-alpha2-context.md"
    context.parent.mkdir(parents=True)
    context.write_text("context", encoding="utf-8")

    def fake(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if failure.get("error"):
            raise failure["error"]  # type: ignore[misc]
        if output is not None:
            Path(command[2]).write_text(output, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    run = MagicMock(side_effect=fake)
    monkeypatch.setattr(release_notes.subprocess, "run", run)
    return run


def test_draft_sends_the_prompt_on_stdin_and_writes_validated_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = drafting(tmp_path, monkeypatch, output=f"\n{GOOD_ALPHA}\n")
    context = tmp_path / "build/release-notes/v0.4.34-alpha2-context.md"
    path = release_notes.draft_notes(tmp_path, "0.4.34-alpha2", context)
    assert path == tmp_path / "build/release-notes/v0.4.34-alpha2.md"
    assert path.read_text(encoding="utf-8") == GOOD_ALPHA + "\n"
    kwargs = run.call_args.kwargs
    assert "v0.4.34-alpha2" in kwargs["input"]
    assert "build/release-notes/v0.4.34-alpha2-context.md" in kwargs["input"]
    assert "skills/release-notes/SKILL.md" in kwargs["input"]
    assert kwargs["cwd"] == tmp_path and kwargs["check"] is True
    assert kwargs["timeout"] == release_notes.AGENT_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "error,message",
    [
        (subprocess.CalledProcessError(3, ["agent"]), "status 3"),
        (subprocess.TimeoutExpired(["agent"], 1), "did not finish"),
        (FileNotFoundError("agent"), "Could not start"),
    ],
)
def test_draft_agent_failures_are_explicit_and_keep_their_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
) -> None:
    drafting(tmp_path, monkeypatch, output=GOOD_ALPHA, error=error)
    context = tmp_path / "build/release-notes/v0.4.34-alpha2-context.md"
    with pytest.raises(RuntimeError, match=message) as raised:
        release_notes.draft_notes(tmp_path, "0.4.34-alpha2", context)
    assert raised.value.__cause__ is error
    assert not (tmp_path / "build/release-notes/v0.4.34-alpha2.md").exists()


@pytest.mark.parametrize("output", [None, "  \n"])
def test_draft_without_agent_output_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str | None
) -> None:
    drafting(tmp_path, monkeypatch, output=output)
    context = tmp_path / "build/release-notes/v0.4.34-alpha2-context.md"
    with pytest.raises(RuntimeError, match="produced no notes"):
        release_notes.draft_notes(tmp_path, "0.4.34-alpha2", context)


def test_draft_rejects_invalid_agent_notes_without_writing_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drafting(tmp_path, monkeypatch, output="### New\n- Fixes #4")
    context = tmp_path / "build/release-notes/v0.4.34-alpha2-context.md"
    with pytest.raises(RuntimeError, match="closing keyword"):
        release_notes.draft_notes(tmp_path, "0.4.34-alpha2", context)
    assert not release_notes.notes_file(tmp_path, "0.4.34-alpha2").exists()


VERSION = "0.4.34-alpha2"
RELEASES = history("v0.4.33", "v0.4.34-alpha1")


@pytest.fixture
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(release, "run", MagicMock(return_value=HEAD))
    directory = tmp_path / "build/release-notes"
    directory.mkdir(parents=True)
    (directory / f"v{VERSION}.md").write_text(GOOD_ALPHA, encoding="utf-8")
    (directory / f"v{VERSION}-context.md").write_text(f"Head: {HEAD}\n", encoding="utf-8")
    return tmp_path


def prepare(root: Path, **options: object) -> Path | None:
    settings: dict[str, object] = {"mode": "default", "interactive": False}
    return release_notes.prepare_notes(root, REPO, VERSION, RELEASES, **(settings | options))  # type: ignore[arg-type]


def test_default_mode_uses_fresh_notes_and_ends_with_the_compare_link(stored: Path) -> None:
    body = prepare(stored)
    assert body == release_notes.body_file(stored, VERSION)
    assert body is not None
    text = body.read_text(encoding="utf-8")
    assert text.startswith(GOOD_ALPHA)
    assert text.endswith(
        f"\n\n**Full Changelog**: https://github.com/{REPO}/compare/v0.4.34-alpha1...v{VERSION}\n"
    )


def test_default_mode_rejects_notes_written_for_another_commit(stored: Path) -> None:
    release_notes.context_file(stored, VERSION).write_text("Head: " + "d" * 40, encoding="utf-8")
    with pytest.raises(RuntimeError, match="another commit"):
        prepare(stored)
    assert prepare(stored, check_head=False) is not None


def test_default_mode_without_context_counts_as_stale(stored: Path) -> None:
    release_notes.context_file(stored, VERSION).unlink()
    with pytest.raises(RuntimeError, match="another commit"):
        prepare(stored)


def test_default_mode_without_notes_lists_the_options(stored: Path) -> None:
    release_notes.notes_file(stored, VERSION).unlink()
    with pytest.raises(RuntimeError) as error:
        prepare(stored)
    for option in ("--auto-notes", "--notes PATH", "--no-notes", "skills/release-notes"):
        assert option in str(error.value)


def test_path_mode_uses_and_validates_the_chosen_file(stored: Path) -> None:
    chosen = stored / "mine.md"
    chosen.write_text("### Fixed\n- A fix.", encoding="utf-8")
    body = prepare(stored, mode="path", path=chosen)
    assert body is not None and body.read_text(encoding="utf-8").startswith("### Fixed")
    chosen.write_text("no bullets", encoding="utf-8")
    with pytest.raises(RuntimeError, match="bullet"):
        prepare(stored, mode="path", path=chosen)
    with pytest.raises(RuntimeError, match="does not exist"):
        prepare(stored, mode="path", path=stored / "missing.md")


def test_none_mode_skips_notes_with_a_warning(
    stored: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert prepare(stored, mode="none") is None
    assert "without release notes" in capsys.readouterr().out
    assert not release_notes.body_file(stored, VERSION).exists()


@pytest.fixture
def drafted(stored: Path, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    gather = MagicMock(return_value=release_notes.context_file(stored, VERSION))
    draft = MagicMock(return_value=release_notes.notes_file(stored, VERSION))
    monkeypatch.setattr(release_notes, "gather_context", gather)
    monkeypatch.setattr(release_notes, "draft_notes", draft)
    return draft


def test_auto_mode_with_yes_continues_and_prints_the_notes(
    stored: Path, drafted: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    assert prepare(stored, mode="auto", assume_yes=True) is not None
    drafted.assert_called_once()
    assert "Pin a category" in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["y", "YES"])
def test_auto_mode_on_a_terminal_continues_when_approved(
    stored: Path, drafted: MagicMock, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or answer)
    assert prepare(stored, mode="auto", interactive=True) is not None
    assert prompts == [f"Publish v{VERSION} with these notes? [y/N] "]


@pytest.mark.parametrize("answer", ["n", "", "maybe"])
def test_auto_mode_on_a_terminal_stops_unless_approved(
    stored: Path, drafted: MagicMock, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    with pytest.raises(RuntimeError, match="Stopped before releasing"):
        prepare(stored, mode="auto", interactive=True)
    assert not release_notes.body_file(stored, VERSION).exists()


def test_auto_mode_without_a_terminal_stops_for_review(stored: Path, drafted: MagicMock) -> None:
    with pytest.raises(RuntimeError, match="review them and run release again.*--yes"):
        prepare(stored, mode="auto")
    assert not release_notes.body_file(stored, VERSION).exists()


def test_apply_notes_replaces_the_release_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = MagicMock(return_value="")
    monkeypatch.setattr(release, "run", run)
    body = tmp_path / "v1-body.md"
    release.apply_notes(tmp_path, REPO, "v1.0.0", body)
    run.assert_called_once_with(
        tmp_path, "gh", "release", "edit", "v1.0.0", "--repo", REPO, "--notes-file", str(body)
    )


def test_apply_notes_failure_names_the_retry_command_and_keeps_its_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = RuntimeError("gh command failed")
    monkeypatch.setattr(release, "run", MagicMock(side_effect=failure))
    body = tmp_path / "v1-body.md"
    with pytest.raises(RuntimeError) as error:
        release.apply_notes(tmp_path, REPO, "v1.0.0", body)
    assert "published, but its notes were not set" in str(error.value)
    assert f"gh release edit v1.0.0 --notes-file {body}" in str(error.value)
    assert error.value.__cause__ is failure

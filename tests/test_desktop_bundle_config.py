"""
tests/test_desktop_bundle_config.py

Guards the desktop bundling contract, which no other test reaches.

The bundle is assembled by an overlay config plus a pair of shell scripts, and
the pieces have to agree on three things: that the overlay actually maps the
embedded interpreter into the bundle, that the workflows call the shared
scripts rather than reimplementing them, and that the artifact names and paths
the workflows glob are the ones the build profile produces.

These assertions are cheap; the failures they prevent surface only after a full
CI build has already been paid for.
"""

import json
import os
import re

import pytest
from PIL import Image

import bump_desktop_version

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESKTOP = os.path.join(REPO_ROOT, "desktop")
TAURI_CONF = os.path.join(DESKTOP, "src-tauri", "tauri.conf.json")
BUNDLE_CONF = os.path.join(DESKTOP, "src-tauri", "tauri.bundle.json")
CARGO_TOML = os.path.join(DESKTOP, "src-tauri", "Cargo.toml")
WORKFLOWS = os.path.join(REPO_ROOT, ".github", "workflows")

SCRIPTS = {
    "macos": os.path.join(DESKTOP, "scripts", "macos"),
    "windows": os.path.join(DESKTOP, "scripts", "windows"),
}
DOWNLOAD_SCRIPT = {
    "macos": os.path.join(SCRIPTS["macos"], "download-py.sh"),
    "windows": os.path.join(SCRIPTS["windows"], "download-py.ps1"),
}

# `tauri build` writes each bundle target to its own directory, and the name is
# not always the target's: "app" lands in bundle/macos/.
TARGET_DIRS = {"app": "macos", "dmg": "dmg", "msi": "msi", "nsis": "nsis"}

PUBLISH_WORKFLOW = os.path.join(WORKFLOWS, "publish-release.yml")

# Every place the desktop version is written now lives in
# bump_desktop_version.VERSION_SITES (nine files, ten literals) — the single
# definition shared with the one-command bump script. desktop-version.lock is
# the CI anchor: it is committed and read by the consistency test on every
# run, so a version bump that misses a site fails here instead of shipping a
# mismatched bundle. The consistency test below reads the expected version
# from tauri.conf.json, the single source of truth, and checks every site
# against it.
VERSION_SITES = bump_desktop_version.VERSION_SITES


def _upload_artifact_names(workflow_text):
    """Artifact names uploaded by jobs defined in one workflow file."""
    return set(
        re.findall(
            r"uses:\s*actions/upload-artifact@v\d+(?:\.\d+)*\s*\n\s*with:\s*\n\s*name:\s*(\S+)",
            workflow_text,
        )
    )


def _workflow_call_targets(workflow_text):
    """Local reusable workflows a file calls via `uses: ./.github/workflows/x.yml`."""
    return set(
        re.findall(r"uses:\s*\./\.github/workflows/([\w.-]+\.yml)", workflow_text)
    )


def _push_branches(workflow_text):
    """The `on: push: branches:` list of a workflow."""
    block = re.search(r"(?m)^\s+push:\n\s+branches:\n((?:\s+- .+\n)+)", workflow_text)
    assert block, "workflow has no push-branches trigger"
    return set(re.findall(r'(?m)- "?([^"\n]+?)"?\s*$', block.group(1)))


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


@pytest.fixture(scope="module")
def tauri_conf():
    return json.loads(_read(TAURI_CONF))


def test_product_name_matches_cargo_bin_name(tauri_conf):
    """
    Not required by Tauri — the two names govern different artifacts. The macOS
    .app filename follows productName, while build-desktop-windows.yml greps
    for a hardcoded `mtga-draft-desktop.exe`, which follows the Cargo [[bin]]
    name. Pinned equal so a rename cannot satisfy one and break the other's
    artifact check.
    """
    cargo = _read(CARGO_TOML)
    match = re.search(r"\[\[bin\]\](?:[^\[]*?)name\s*=\s*\"([^\"]+)\"", cargo)
    assert match, "no [[bin]] name found in src-tauri/Cargo.toml"
    assert match.group(1) == tauri_conf["productName"]


def test_bundle_targets_are_macos_and_windows_only(tauri_conf):
    """
    Linux is not a supported platform: there is no build-desktop-linux.yml and
    no scripts/linux/. Leaving deb/rpm in the target list would make a local
    `tauri build` on any Linux host emit bundles nothing tests or ships.
    """
    bundle = json.loads(_read(BUNDLE_CONF))
    assert set(bundle["bundle"]["targets"]) == {"msi", "nsis", "app", "dmg"}


def test_bundle_overlay_ships_the_embedded_interpreter():
    """
    Without this resource mapping the bundle has no Python at all and the app
    dies at startup.
    """
    bundle = json.loads(_read(BUNDLE_CONF))
    assert bundle["bundle"]["active"] is True
    assert bundle["bundle"]["resources"]["pyembed/python"] == "./"


@pytest.mark.parametrize(
    "workflow",
    ["build-desktop-macos.yml", "build-desktop-windows.yml"],
)
def test_desktop_workflow_calls_the_shared_scripts(workflow):
    """
    Local and CI builds must not drift: the workflows invoke
    desktop/scripts/<os>/* rather than reimplementing the build inline.
    """
    text = _read(os.path.join(WORKFLOWS, workflow))
    platform = workflow.removeprefix("build-desktop-").removesuffix(".yml")
    assert f"desktop/scripts/{platform}/" in text.replace("\\", "/")


def test_upload_globs_match_the_bundle_profile():
    """
    `--profile bundle-release` puts artifacts under target/bundle-release/.
    A stale `target/release/` glob would fail only at the upload step, after a
    full build has already been paid for.
    """
    for workflow in (
        "build-desktop-macos.yml",
        "build-desktop-windows.yml",
    ):
        text = _read(os.path.join(WORKFLOWS, workflow))
        assert "desktop/target/bundle-release/bundle/" in text, workflow
        assert "if-no-files-found: error" in text, workflow


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_desktop_workflow_script_paths_exist(platform):
    """
    test_desktop_workflow_calls_the_shared_scripts only proves the directory is
    mentioned. Every script path the workflow actually invokes must resolve, or
    the leg dies at the step that calls it — after the toolchain, npm ci and the
    Rust cache have all been paid for.
    """
    text = _read(os.path.join(WORKFLOWS, f"build-desktop-{platform}.yml"))
    referenced = set(
        re.findall(r"desktop[\\/]scripts[\\/][\w\\/.-]+\.(?:sh|ps1)", text)
    )
    assert referenced, f"no script invocations found in build-desktop-{platform}.yml"
    for rel in referenced:
        path = os.path.join(REPO_ROOT, rel.replace("\\", os.sep).replace("/", os.sep))
        assert os.path.exists(path), f"{rel} is invoked but missing"


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_workflow_builds_rust_and_downloads_python_for_the_same_target(platform):
    """
    The Rust target triple and the python-build-standalone triple are written
    out separately, once for `dtolnay/rust-toolchain` and once as the argument
    to download-py. A mismatch links a binary of one architecture against an
    interpreter of another, and only fails deep into `tauri build`.
    """
    text = _read(os.path.join(WORKFLOWS, f"build-desktop-{platform}.yml"))
    rust_target = re.search(r"targets:\s*(\S+)", text)
    assert rust_target, "no rust-toolchain target declared"
    download = re.search(r"download-py\.(?:sh|ps1)\s+(\S+)", text)
    assert download, "download-py is called without an explicit target triple"
    assert download.group(1) == rust_target.group(1)


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_embedded_python_version_is_pinned_identically_across_platforms(platform):
    """
    Each download script carries its own PYTHON_VERSION/TAG literal. Nothing
    links them, so an update to one silently ships a macOS build and a Windows
    build running different interpreters — a class of bug that only appears as
    a behavioural difference between platforms, never as a build failure.
    """
    reference = _read(DOWNLOAD_SCRIPT["macos"])
    text = _read(DOWNLOAD_SCRIPT[platform])
    for field in ("PYTHON_VERSION", "TAG"):
        expected = re.search(rf"{field}\s*=\s*\"([\d.]+)\"", reference)
        actual = re.search(rf"{field}\s*=\s*\"([\d.]+)\"", text)
        assert actual, f"{field} not found in the {platform} download script"
        assert actual.group(1) == expected.group(1), field


def test_upload_globs_cover_every_configured_bundle_target():
    """
    The two workflows split one shared target list between them. An added
    target that no workflow globs is built and thrown away; a globbed directory
    no target produces trips `if-no-files-found: error` at the upload step,
    failing a build that otherwise succeeded.
    """
    targets = json.loads(_read(BUNDLE_CONF))["bundle"]["targets"]
    expected = {TARGET_DIRS[target] for target in targets}

    globbed = set()
    for workflow in ("build-desktop-macos.yml", "build-desktop-windows.yml"):
        text = _read(os.path.join(WORKFLOWS, workflow))
        globbed |= set(
            re.findall(r"desktop/target/bundle-release/bundle/(\w+)/", text)
        )
    assert globbed == expected


@pytest.mark.parametrize("script", ["download-py.ps1", "build.ps1"])
def test_windows_scripts_check_native_exit_codes(script):
    """
    PowerShell's $ErrorActionPreference = "Stop" does not apply to native
    executables, so a failed `uv pip install` leaves $LASTEXITCODE set and the
    script sails on to produce a bundle missing that package. The macOS scripts
    get this from `set -e`; the Windows ones must check by hand, and this leg
    has never been run against a real failure.
    """
    text = _read(os.path.join(SCRIPTS["windows"], script))
    native = re.findall(r"(?m)^\s*(?:[\w.-]+\.exe|npm)\b", text)
    assert native, f"no native invocations found in {script}"
    assert len(re.findall(r"\$LASTEXITCODE", text)) >= len(native)


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_desktop_workflows_are_reachable_without_the_gh_cli(platform):
    """
    workflow_dispatch alone requires the Actions web UI or `gh`. A push trigger
    on a dedicated branch namespace is what makes these legs runnable from a
    terminal without either; it is deliberately not a real branch, so a full
    Rust + numba build is never on the path of ordinary work.
    """
    text = _read(os.path.join(WORKFLOWS, f"build-desktop-{platform}.yml"))
    branches = re.findall(r"(?m)^\s+- \"?(ci/desktop[\w*-]*)\"?\s*$", text)
    assert branches, "no ci/desktop* push trigger"
    assert "workflow_dispatch:" in text


def test_configured_icons_exist_at_their_declared_sizes(tauri_conf):
    """
    tauri.conf.json names icon paths but nothing validates them until a bundle
    build: a missing file fails `tauri build`, and a wrongly-sized PNG is worse
    still — it bundles silently and only looks wrong on a user's dock. The
    declared size is the filename, so it can be checked directly.
    """
    icon_root = os.path.join(DESKTOP, "src-tauri")
    declared = tauri_conf["bundle"]["icon"]
    assert declared, "no icons declared in tauri.conf.json"

    for rel in declared:
        path = os.path.join(icon_root, rel.replace("/", os.sep))
        assert os.path.exists(path), f"{rel} is declared but missing"

        match = re.fullmatch(r"(\d+)x\1(?:@(\d+)x)?\.png", os.path.basename(rel))
        if match:
            expected = int(match.group(1)) * int(match.group(2) or 1)
            with Image.open(path) as img:
                assert img.size == (expected, expected), rel


def test_icons_are_not_the_tauri_template_defaults():
    """
    The template ships a cyan/yellow pytauri logo. Shipping it would brand the
    release as a scaffold; the swap is easy to lose in a regenerate-icons step,
    and nothing else in CI looks at pixels. Sampled rather than hashed so the
    artwork can be retouched without editing this test.
    """
    path = os.path.join(DESKTOP, "src-tauri", "icons", "icon.png")
    with Image.open(path) as img:
        colors = img.convert("RGB").resize((16, 16), Image.BOX).getcolors(256)

    template_cyan = (36, 200, 219)
    assert not any(
        all(abs(channel - ref) < 30 for channel, ref in zip(color, template_cyan))
        for _, color in colors
    ), "icon.png still contains the pytauri template cyan"


def test_desktop_version_is_consistent_across_manifests():
    """
    The desktop app carries its version in ten literals across nine files.
    tauri.conf.json is the single source of truth — it names the .dmg/.msi,
    fills Info.plist, and drives the release tag. Every other literal exists to
    be consistent with it, and bump_desktop_version.py rewrites them all from
    one input, so a stale one is invisible until someone reads it and believes
    it (or a release is named after it).

    desktop-version.lock is the committed anchor for this guard: it holds the
    same literal as every manifest, and because it is checked out in CI, a
    version bump that misses a site fails the build here instead of shipping a
    mismatched bundle.
    """
    expected = json.loads(_read(TAURI_CONF))["version"]

    for rel, pattern, count in VERSION_SITES:
        path = os.path.join(REPO_ROOT, rel)
        found = re.findall(pattern, _read(path))[:count]
        assert len(found) == count, f"{rel}: expected {count} version literals"
        for version in found:
            assert (
                version == expected
            ), f"{rel} says {version}, tauri.conf.json says {expected}"


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_desktop_workflows_build_the_branches_releases_come_from(platform):
    """
    publish-release.yml is tagged, not branched: a release is cut by pushing a
    v* tag, and the leg workflows are what build its artifacts.

    A tag can be pushed from any commit, but releases are cut from main, so the
    desktop workflows must still build on main — otherwise a release would go
    out with no desktop bundle built and no failure anywhere to say so. This is
    the trigger half; test_release_artifacts_include_the_desktop_bundles covers
    the wiring half.
    """
    branches = _push_branches(
        _read(os.path.join(WORKFLOWS, f"build-desktop-{platform}.yml"))
    )
    for required in ("main", "master"):
        assert required in branches, (
            f"build-desktop-{platform}.yml does not build on {required} "
            f"(builds on {sorted(branches)})"
        )


def test_release_is_cut_from_a_tag_not_a_branch_push():
    """A merge must not publish a release; pushing a v* tag is the deliberate act.

    Also pins that the workflow reconciles the tag it was triggered by against
    tauri.conf.json: silently publishing v<file version> while the tag says
    something else is how a release ends up named for a version nobody tagged.
    """
    publish = _read(PUBLISH_WORKFLOW)

    assert re.search(r"(?m)^\s+tags:\n\s+- ", publish), (
        "publish-release.yml must trigger on tags"
    )
    assert not re.search(r"(?m)^\s+branches:\n(?:\s+- .+\n)+", publish), (
        "publish-release.yml must not trigger on branch pushes"
    )
    assert "GITHUB_REF" in publish and "GITHUB_REF_NAME" in publish, (
        "publish-release.yml must read the pushed tag from GITHUB_REF"
    )
    # Assert the comparison itself, not just the failure message: a message can
    # survive in dead code, and the guard is the predicate that must exist.
    assert re.search(
        r"if\s+is_tag\s+and\s+ref_name\s*!=\s*f['\"]v\{version\}", publish
    ), "publish-release.yml must compare the pushed tag against the version file"


def test_release_artifacts_include_the_desktop_bundles():
    """
    The desktop bundles ARE the release artifacts. publish-release.yml builds
    them by calling the validated build-desktop-*.yml workflows (it used to
    keep a mirrored copy of their steps, which drifted and produced release-only
    failures), and the publish job attaches the .dmg/.msi/.exe to the Release.
    Downloads must be scoped by explicit `name:` — a blanket `merge-multiple`
    grab would silently flatten the wrong artifacts into the publish step.

    A reusable-workflow call cannot be given `continue-on-error` (actionlint:
    only name/uses/with/secrets/needs/if/permissions are allowed), so a red
    desktop leg now fails the release instead of being ignored. That is the
    stricter contract this test also pins.
    """
    publish = _read(PUBLISH_WORKFLOW)

    # The bundles must come from the same workflows CI validates, not a copy.
    called = _workflow_call_targets(publish)
    for platform in ("macos", "windows"):
        expected = f"build-desktop-{platform}.yml"
        assert expected in called, (
            f"publish-release.yml does not call {expected}; it calls {sorted(called)}"
        )

    # And those workflows must actually produce the artifacts the publish job
    # downloads by name, so the call cannot silently point at an empty build.
    desktop_artifacts = set()
    for platform in ("macos", "windows"):
        desktop_artifacts |= _upload_artifact_names(
            _read(os.path.join(WORKFLOWS, f"build-desktop-{platform}.yml"))
        )
    assert desktop_artifacts, "the desktop workflows upload nothing"

    for name in desktop_artifacts:
        assert f"name: {name}" in publish, (
            f"publish-release.yml does not download {name}"
        )

    # A mirror would reintroduce the drift; assert the inline build steps are gone.
    assert "tauri build" not in publish, (
        "publish-release.yml must not build the desktop app itself — call the "
        "build-desktop-*.yml workflows instead"
    )
    # Match the YAML key, not a mention of it in a comment: the file explains
    # in prose why the key is unavailable, which must not trip this guard.
    assert not re.search(r"(?m)^\s*continue-on-error\s*:", publish), (
        "continue-on-error is not permitted on a reusable-workflow call"
    )

    for pattern in (
        "release_assets/macos/**/*.dmg",
        "release_assets/windows/**/*.msi",
        "release_assets/windows/**/*.exe",
    ):
        assert pattern in publish, f"publish-release.yml does not attach {pattern}"

    assert "merge-multiple" not in publish, "publish downloads must use explicit name:"

    # upload-artifact@v4 strips the common workspace prefix but keeps the
    # bundle subdirs (bundle/dmg/*.dmg -> dmg/*.dmg), so the publish step must
    # collect assets recursively — a top-level-only glob silently publishes an
    # empty release (v1.0.0-pre shipped with zero assets this way).
    assert "os.walk" in publish, (
        "publish-release.yml must collect release assets recursively (os.walk)"
    )
    assert "raise SystemExit" in publish, (
        "publish-release.yml must fail loud when no bundle assets are found, "
        "instead of publishing an empty release"
    )

    # The tag derives from the desktop version (tauri.conf.json), not a
# legacy APPLICATION_VERSION-derived scheme.
    assert "tauri.conf.json" in publish
    assert "MTGA_Draft_Tool_V" not in publish


# --- uiScale zoom clamp: one definition, two readers ------------------------
#
# The pre-paint script in desktop/index.html and the settings layer's
# state/scale.ts each apply the uiScale clamp (0.4-2.5, out-of-range factors
# clamped to the bounds, junk -> 1). The script
# runs synchronously before the bundle loads, so it cannot import the TS
# module; instead vite.config.ts rewrites its bound literals from
# state/uiScaleClamp.ts at build time. These guards pin the source to that
# module in both directions, mirroring the shape-guard pattern above.

UI_SCALE_CLAMP_MODULE = os.path.join(DESKTOP, "src", "state", "uiScaleClamp.ts")
UI_SCALE_SETTINGS = os.path.join(DESKTOP, "src", "state", "scale.ts")
UI_SCALE_INDEX_HTML = os.path.join(DESKTOP, "index.html")
UI_SCALE_VITE_CONFIG = os.path.join(DESKTOP, "vite.config.ts")


def test_pre_release_workflow_guards_its_deliberate_differences():
    """publish-pre-release.yml must keep its deliberate differences from the
    real release: a pre-v* tag instead of v*, prerelease publication, and a
    tag that is validated against tauri.conf.json. Reverting any of them would
    fire the harness on ordinary work or collide with the real release tag.
    The release-notes extraction regex must stay in sync with the real release
    path (the `\$` -> `$` fix applies to both)."""
    pre = _read(os.path.join(WORKFLOWS, "publish-pre-release.yml"))
    release = _read(PUBLISH_WORKFLOW)

    assert re.search(r'(?m)^\s+tags:\n\s+- "pre-v\*"', pre), (
        "pre-release must trigger on a pre-v* tag"
    )
    assert "workflow_dispatch:" in pre
    assert "softprops/action-gh-release@v3" in pre
    assert "prerelease: true" in pre
    assert "pre-v{version}" in pre
    assert "body_path: release_body.md" in pre
    assert "generate_release_notes: true" in pre

    notes_regex = (
        r"(===================== RELEASE NOTES .*? =====================\n.*?)"
        r"(?=\n===================== RELEASE NOTES|$)"
    )
    assert notes_regex in pre and notes_regex in release


def test_ui_scale_clamp_bounds_agree_across_pre_paint_and_settings():
    """
    If the two sides' clamp bounds drift apart, a corrupted/legacy stored
    scale zooms differently at first paint than after settings load. The
    shared definition is state/uiScaleClamp.ts: index.html's pre-paint script
    carries its literals (rewritten by the build), and scale.ts must import the
    module rather than hard-code its own copy.
    """
    module = _read(UI_SCALE_CLAMP_MODULE)
    html = _read(UI_SCALE_INDEX_HTML)
    scale = _read(UI_SCALE_SETTINGS)

    mod_min = re.search(r"UI_SCALE_MIN = ([0-9.]+)", module)
    mod_max = re.search(r"UI_SCALE_MAX = ([0-9.]+)", module)
    assert mod_min and mod_max, "uiScaleClamp.ts must declare UI_SCALE_MIN/MAX"

    html_min = re.search(r"const UI_SCALE_MIN = ([0-9.]+)", html)
    html_max = re.search(r"const UI_SCALE_MAX = ([0-9.]+)", html)
    assert html_min and html_max, "index.html pre-paint must declare UI_SCALE_MIN/MAX"

    assert html_min.group(1) == mod_min.group(1), (
        "index.html pre-paint floor drifted from uiScaleClamp.ts"
    )
    assert html_max.group(1) == mod_max.group(1), (
        "index.html pre-paint ceiling drifted from uiScaleClamp.ts"
    )

    assert re.search(r'from "\./uiScaleClamp"', scale), (
        "scale.ts must import the clamp from ./uiScaleClamp"
    )
    assert "clampUiScale" in scale, "scale.ts must use the shared clampUiScale"
    assert not re.search(r"0\.4|2\.5", scale), (
        "scale.ts must not hard-code its own clamp bounds"
    )


def test_ui_scale_clamp_injection_is_wired_into_the_build():
    """
    Checkbox 1 depends on the pre-paint script receiving its bounds from the
    shared module at build time. If the transformIndexHtml wiring were removed,
    index.html's literals would be test-enforced only — this guards the
    mechanism itself, the same way the workflow/script guards above do.
    """
    config = _read(UI_SCALE_VITE_CONFIG)
    assert "uiScaleClamp" in config, "vite.config.ts must import state/uiScaleClamp"
    assert "rewriteUiScaleBounds" in config, (
        "vite.config.ts must use rewriteUiScaleBounds"
    )
    assert "transformIndexHtml" in config, (
        "the clamp must be wired as an index.html transform"
    )


# --- Release vs pre-release tags, and the research workflows -----------------


def test_release_and_pre_release_tag_patterns_are_mutually_exclusive():
    """A v* release tag and a pre-v* pre-release tag must never both fire.

    The pre- prefix sits outside the release workflow's glob, so no negative
    pattern is needed. A change to either glob that makes them overlap would
    publish the same tag twice, once as latest and once as prerelease.
    """
    release = _read(os.path.join(WORKFLOWS, "publish-release.yml"))
    pre = _read(os.path.join(WORKFLOWS, "publish-pre-release.yml"))

    release_tags = re.search(r"(?m)^\s+tags:\n((?:\s+- .+\n)+)", release)
    pre_tags = re.search(r"(?m)^\s+tags:\n((?:\s+- .+\n)+)", pre)
    assert release_tags and pre_tags, "both workflows must trigger on tags"
    assert re.search(r'(?m)-\s+"v\*"', release_tags.group(1)), (
        "release must trigger on v*"
    )
    assert re.search(r'(?m)-\s+"pre-v\*"', pre_tags.group(1)), (
        "pre-release must trigger on pre-v*"
    )
    assert "pre-v" not in release_tags.group(1), (
        "pre-release tags must not be excluded with a negative glob — use a "
        "prefix outside v* so the two patterns cannot overlap"
    )


def test_pre_release_builds_via_reusable_workflows():
    """The pre-release harness must call the same build workflows as CI.

    It used to mirror their steps and drifted onto a retired macOS runner and
    a floating Rust toolchain — the exact defects that broke 1.0.7.
    """
    pre = _read(os.path.join(WORKFLOWS, "publish-pre-release.yml"))
    called = _workflow_call_targets(pre)
    for platform in ("macos", "windows"):
        assert f"build-desktop-{platform}.yml" in called, (
            f"pre-release does not call build-desktop-{platform}.yml"
        )
    # Match YAML values, not the comment that explains the historical drift.
    assert re.search(r"(?m)^\s+runs-on:\s*macos-14\s*$", pre) is None, (
        "retired macOS 14 runner is still referenced"
    )
    assert re.search(r"(?m)^\s+uses:\s*dtolnay/rust-toolchain@stable", pre) is None, (
        "a floating Rust toolchain can reintroduce the resource-placement bug"
    )
    assert not re.search(r"(?m)^\s+branches:\n\s+- pre-release", pre), (
        "pre-release must be tag-triggered, not branch-triggered"
    )


def test_research_workflows_use_our_pages_and_our_sets():
    """The replay/fitting workflows must fetch from this repo's Pages.

    Pointing them at unrealities.github.io made them depend on another
    project's site; pointing them at Olld47 with the upstream set list made
    seven of ten downloads 404 (those sets have no dataset here).
    """
    for name in (
        "advisor-replay.yml",
        "lane-accuracy.yml",
        "deck-score-features.yml",
    ):
        text = _read(os.path.join(WORKFLOWS, name))
        assert "unrealities.github.io" not in text, (
            f"{name} still downloads datasets from the upstream Pages"
        )
        assert "olld47.github.io/MTGA_Draft_17Lands/" in text, (
            f"{name} does not use our Pages URL"
        )
        # None of the upstream-only sets may appear in the default matrix.
        for gone in ("DFT", "FDN", "FIN", "MSH", "SOS", "TLA", "TMT"):
            assert f'"{gone}"' not in text, (
                f"{name} still lists {gone}, which has no dataset on our Pages"
            )


def test_advisor_replay_is_manual_only():
    """A replay downloads a full 17Lands dump per set; it must not run on PRs."""
    text = _read(os.path.join(WORKFLOWS, "advisor-replay.yml"))
    assert re.search(r"(?m)^\s+pull_request:", text) is None, (
        "advisor-replay must not auto-run on pull requests"
    )
    assert re.search(r"(?m)^\s+workflow_dispatch:", text), (
        "advisor-replay must remain manually dispatchable"
    )


@pytest.mark.parametrize(
    "workflow",
    ["publish-release.yml", "publish-pre-release.yml"],
)
def test_release_body_script_survives_shell_double_quoting(workflow):
    """The body generator runs inside python -c "...".

    The shell consumes double quotes before Python sees the program. An
    unpaired quote closes the string early, but so does a *paired* one: the
    first quote flips shell quoting to off, and the code in between is parsed
    as shell commands. That is how both the pre-release and the release body
    steps broke. Checking for an even quote count is not enough — run the
    actual shell expansion and compile what Python would receive.
    """
    import subprocess
    import sys
    import tempfile

    import yaml

    parsed = yaml.safe_load(_read(os.path.join(WORKFLOWS, workflow)))
    steps = [st for st in parsed["jobs"]["publish"]["steps"] if st.get("id") == "prep_release"]
    assert steps, f"{workflow} has no prep_release step"
    run = steps[0]["run"]
    marker = 'python -c "'
    assert marker in run, "release body must be a python -c program"
    code = run.split(marker, 1)[1].rsplit('"', 1)[0]

    # No double quote may appear inside the Python program at all. Paired
    # quotes can look harmless in isolation but still flip shell quoting state
    # mid-script, which corrupts everything between them.
    offenders = [
        (i, line.strip())
        for i, line in enumerate(code.splitlines(), 1)
        if '"' in line
    ]
    assert not offenders, (
        f"{workflow}'s python -c block contains double quotes; the shell "
        f"would reinterpret them: {offenders[:3]}"
    )

    # Run the literal `python -c "..."` line through bash, exactly as Actions
    # does. A syntax error from the shell or from Python means the quoting is
    # broken. Point python at a no-op checker so the step cannot touch a real
    # release: it compiles the program it receives instead of running it.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
        f.write("import sys; compile(sys.stdin.read(), '<release>', 'exec')\n")
        checker = f.name
    try:
        run = run.replace("python -c ", f"{sys.executable} {checker} ", 1)
        result = subprocess.run(["bash", "-c", run], capture_output=True, text=True)
    finally:
        os.unlink(checker)

    assert result.returncode == 0, (
        f"{workflow}'s release-body script does not survive shell quoting:\n"
        f"{result.stderr}"
    )

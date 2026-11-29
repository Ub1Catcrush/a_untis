#!/usr/bin/env python3
"""Release helper for A*Untis (no third-party dependencies).

  release_tool.py check [--require-new-tag]
      Pre-release check. Fails (exit 1) with ::error:: annotations when the version numbers of
      dependencies.gradle, app/build.gradle.kts (the literals F-Droid reads), the F-Droid recipe and the
      fastlane changelog disagree, or when something F-Droid's scanner rejects is present.

  release_tool.py bump --version X.Y.Z --changelog-en TEXT [--changelog-de TEXT]
      Writes the new version into all of those files and creates the changelog files.
"""
import argparse
import glob
import os
import re
import subprocess
import sys

DEPS = "dependencies.gradle"
KTS = "app/build.gradle.kts"
RECIPE = "fdroid/metadata/com.webuntis.dashboard.yml"
SETTINGS = "settings.gradle.kts"
CHANGELOG_GLOB = "fastlane/metadata/android/{loc}/changelogs/{code}.txt"
LOCALES_DIR = "fastlane/metadata/android"
MAX_CHANGELOG_BYTES = 500  # F-Droid limit


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def nl_of(text):
    return "\r\n" if "\r\n" in text else "\n"


def code_of(major, minor, patch):
    return major * 1000000 + minor * 10000 + patch


def parse_deps():
    m = re.search(r"versionMajor:\s*(\d+).*?versionMinor:\s*(\d+).*?versionPatch:\s*(\d+)", read(DEPS), re.S)
    if not m:
        raise SystemExit(f"::error file={DEPS}::cannot find versionMajor/versionMinor/versionPatch")
    return tuple(int(x) for x in m.groups())


def err(errors, msg, file=None):
    errors.append(msg)
    print(f"::error file={file}::{msg}" if file else f"::error::{msg}")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def check(require_new_tag):
    errors = []
    major, minor, patch = parse_deps()
    ver = f"{major}.{minor}.{patch}"
    code = code_of(major, minor, patch)
    print(f"dependencies.gradle: {ver} (versionCode {code})")

    kts = read(KTS)
    mc = re.search(r"(?m)^\s*versionCode\s*=\s*(\d+)\s*$", kts)
    mn = re.search(r'(?m)^\s*versionName\s*=\s*"([^"]+)"\s*$', kts)
    if not mc or not mn:
        err(errors, "versionCode/versionName must be plain literals in app/build.gradle.kts "
                    "(F-Droid auto-update reads them)", KTS)
    else:
        if int(mc.group(1)) != code:
            err(errors, f"versionCode is {mc.group(1)} but dependencies.gradle gives {code}", KTS)
        if mn.group(1) != ver:
            err(errors, f'versionName is "{mn.group(1)}" but dependencies.gradle gives "{ver}"', KTS)

    recipe = read(RECIPE)
    builds = re.findall(r"(?m)^  - versionName:\s*(\S+)\s*\n\s+versionCode:\s*(\d+)", recipe)
    if not builds:
        err(errors, "no Builds entry found", RECIPE)
    else:
        bname, bcode = builds[-1]
        if bname != ver or int(bcode) != code:
            err(errors, f"last Builds entry is {bname}/{bcode}, expected {ver}/{code}", RECIPE)
    cv = re.search(r"(?m)^CurrentVersion:\s*(\S+)", recipe)
    cc = re.search(r"(?m)^CurrentVersionCode:\s*(\d+)", recipe)
    if not cv or cv.group(1) != ver or not cc or int(cc.group(1)) != code:
        err(errors, f"CurrentVersion/CurrentVersionCode should be {ver}/{code}", RECIPE)
    if re.search(r"(?m)^UpdateCheckMode:\s*None", recipe):
        err(errors, "UpdateCheckMode: None - F-Droid reviewers require auto-update (Tags)", RECIPE)

    en = CHANGELOG_GLOB.format(loc="en-US", code=code)
    if not os.path.isfile(en):
        err(errors, f"missing changelog {en}", en)
    for path in glob.glob(CHANGELOG_GLOB.format(loc="*", code=code)):
        size = len(read(path).encode("utf-8"))
        if size > MAX_CHANGELOG_BYTES:
            err(errors, f"changelog is {size} bytes (limit {MAX_CHANGELOG_BYTES})", path)

    if os.path.isfile(SETTINGS) and "foojay-resolver" in read(SETTINGS):
        err(errors, "foojay-resolver plugin: F-Droid's scanner rejects it", SETTINGS)

    if require_new_tag:
        tag = f"v{ver}"
        if git("rev-parse", "--git-dir").returncode != 0:
            err(errors, "not a git checkout - cannot check tags")
        else:
            if git("tag", "-l", tag).stdout.strip():
                err(errors, f"tag {tag} already exists - bump the version")
            tags = git("tag", "-l", "v*", "--sort=-v:refname").stdout.split()
            if tags:
                m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tags[0])
                if m and code_of(*map(int, m.groups())) >= code:
                    err(errors, f"version {ver} is not higher than the latest tag {tags[0]}")

    if errors:
        print(f"\n{len(errors)} problem(s) found.")
        return 1
    print("Pre-release check passed.")
    return 0


def bump(version, en, de):
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version.strip())
    if not m:
        raise SystemExit(f"::error::version must look like 1.2.3, got {version!r}")
    major, minor, patch = (int(x) for x in m.groups())
    ver = f"{major}.{minor}.{patch}"
    code = code_of(major, minor, patch)
    if minor > 99 or patch > 9999:
        raise SystemExit("::error::minor must be <= 99 and patch <= 9999 for the versionCode formula")
    old = code_of(*parse_deps())
    if code <= old:
        raise SystemExit(f"::error::{ver} (code {code}) is not higher than the current version (code {old})")
    en = (en or "").strip()
    if not en:
        raise SystemExit("::error::an English changelog text is required")
    de = (de or "").strip() or en
    for label, text in (("English", en), ("German", de)):
        if len(text.encode("utf-8")) > MAX_CHANGELOG_BYTES:
            raise SystemExit(f"::error::{label} changelog is longer than {MAX_CHANGELOG_BYTES} bytes")

    def sub(path, pattern, repl, count=1, flags=0):
        text = read(path)
        new, n = re.subn(pattern, repl, text, count=count, flags=flags)
        if n == 0:
            raise SystemExit(f"::error file={path}::pattern not found: {pattern}")
        write(path, new)

    sub(DEPS, r"versionMajor:\s*\d+", f"versionMajor:{major}")
    sub(DEPS, r"versionMinor:\s*\d+", f"versionMinor:{minor}")
    sub(DEPS, r"versionPatch:\s*\d+", f"versionPatch:{patch}")
    sub(KTS, r"(?m)^(\s*versionCode\s*=\s*)\d+(\s*)$", rf"\g<1>{code}\g<2>")
    sub(KTS, r'(?m)^(\s*versionName\s*=\s*)"[^"]+"(\s*)$', rf'\g<1>"{ver}"\g<2>')
    sub(RECIPE, r"(?m)^(  - versionName:).*$", rf"\g<1> {ver}", count=0)
    sub(RECIPE, r"(?m)^(    versionCode:).*$", rf"\g<1> {code}", count=0)
    sub(RECIPE, r"(?m)^(    commit:).*$", rf"\g<1> v{ver}", count=0)
    sub(RECIPE, r"(?m)^CurrentVersion:.*$", f"CurrentVersion: {ver}")
    sub(RECIPE, r"(?m)^CurrentVersionCode:.*$", f"CurrentVersionCode: {code}")

    locales = sorted(d for d in os.listdir(LOCALES_DIR) if os.path.isdir(os.path.join(LOCALES_DIR, d)))
    for loc in locales:
        folder = os.path.dirname(CHANGELOG_GLOB.format(loc=loc, code=code))
        os.makedirs(folder, exist_ok=True)
        text = de if loc.lower().startswith("de") else en
        write(CHANGELOG_GLOB.format(loc=loc, code=code), text + "\n")
    print(f"Bumped to {ver} (versionCode {code}); changelogs written for: {', '.join(locales)}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--require-new-tag", action="store_true")
    b = sub.add_parser("bump")
    b.add_argument("--version", required=True)
    b.add_argument("--changelog-en", required=True)
    b.add_argument("--changelog-de", default="")
    a = ap.parse_args()
    if a.cmd == "check":
        sys.exit(check(a.require_new_tag))
    bump(a.version, a.changelog_en, a.changelog_de)


if __name__ == "__main__":
    main()

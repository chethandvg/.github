# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Chethan Dandebala Venkatarama
"""Checks on what a release publishes: the crate, the Python wheels and source package, the npm package.

    package_check.py plan     [--python DIR] [--npm DIR] [--full]
    package_check.py versions [--crate DIR] [--python DIR] [--npm DIR] [--tag vX.Y.Z]
    package_check.py names    [--crate DIR] [--python DIR] [--npm DIR]
    package_check.py crate FILE.crate  [--source DIR]
    package_check.py sdist FILE.tar.gz [--source DIR] [--install ...]
    package_check.py wheel FILE.whl    [--source DIR] [--install ...]
    package_check.py npm   FILE.tgz    [--source DIR] [--install]

    --install for a wheel or a source package: [--tests DIR] [--require REQ ...]
                                               [--python EXE] [--python-version X.Y] [--lowest]

`plan` says what to build (as GitHub step outputs when GITHUB_OUTPUT is set). `versions` checks
that every version field of the repository agrees (and equals the tag), that the version
numbers the READMEs show are that version, and that each package folder holds the repository's
LICENSE and NOTICE. `names` asks the three registries whether each package name is free or
already belongs to this repository, and whether a spelling that the registry treats as the
same name is taken (PyPI and npm ignore `-`, `_` and `.`; PyPI also folds l, i, 1 and o, 0,
which cannot be asked for, so registering the pending publisher is the last word on a PyPI
name). The other commands open one built file and check what it holds; `--source` names the
folder it was built from, whose LICENSE-<id>.txt files must be in it too (for a crate, the
texts in the folder's LICENSES/). With `--install` they also install the file alone in a new
environment. For a wheel or a source package the tests in `--tests` then run against it;
`--python` names the interpreter of that environment, `--python-version` says which version it
must be (the oldest one the package's Requires-Python allows), and `--lowest` pins each
dependency to the oldest release line the package allows. An npm package is loaded the ways
its users will load it.

FILE may be a glob that matches exactly one file. `package_check.py @env` reads its arguments
from PACKAGE_CHECK_ARGS, split as a shell would. Every problem is printed on its own line and
the exit status is then 1. Standard library only (Python 3.11 or later); `--install` also
needs pip, or npm and node; `names` needs the network.
"""

import argparse
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

LICENCE_FILES = ("LICENSE", "NOTICE")
HERE = Path(__file__).resolve().parent
SEMVER = r"\d+\.\d+\.\d+"
# One wheel per platform: the bindings use Python's stable ABI. ci builds the first entry only.
# `floor` marks the wheel that is also tested on the oldest Python the package supports.
WHEELS = [
    {"name": "linux-x86_64", "os": "ubuntu-latest", "target": "x86_64", "floor": True},
    {"name": "linux-aarch64", "os": "ubuntu-24.04-arm", "target": "aarch64", "floor": False},
    {"name": "macos-x86_64", "os": "macos-15-intel", "target": "x86_64", "floor": False},
    {"name": "macos-arm64", "os": "macos-latest", "target": "aarch64", "floor": False},
    {"name": "windows-x64", "os": "windows-latest", "target": "x64", "floor": False},
]
PURE_WHEEL = [{"name": "any", "os": "ubuntu-latest", "target": "", "floor": True}]
# The READMEs promise Linux wheels for glibc 2.17 or later: a Linux wheel must carry this tag.
GLIBC_TAGS = ("manylinux_2_17_", "manylinux2014_")
# What has no place in a published npm package. `src/` has one when the package's own exports lead into it: a
# package without a build step is its source.
NPM_STRAYS = re.compile(
    r"(^|/)(src|tests?|target|node_modules|\.github|\.git)/|\.(rs|py)$|(^|/)Cargo\.(toml|lock)$|(^|/)\.env|\.tgz$"
)
problems: list[str] = []


def read_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def one_file(pattern: str) -> Path:
    found = sorted(glob.glob(pattern))
    if len(found) != 1:
        sys.exit(f"{pattern}: expected exactly one file, found {len(found)}")
    return Path(found[0])


def run(cmd: list[str], cwd: Path | None = None) -> bool:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    done = subprocess.run(cmd, cwd=cwd).returncode == 0
    if not done:
        problems.append(f"failed: {' '.join(str(c) for c in cmd)}")
    return done


def need(names: set[str], wanted: list[str], where: str) -> None:
    problems.extend(f"{where}: {name} is missing" for name in wanted if name not in names)


def second_licences(source: str) -> list[str]:
    """LICENSE-<id>.txt files of a package folder: texts of a second licence that the package must carry."""
    return sorted(p.name for p in Path(source).glob("LICENSE-*.txt")) if source else []


def plan(a: argparse.Namespace) -> None:
    maturin = read_toml(Path(a.python) / "pyproject.toml")["build-system"]["build-backend"] == "maturin"
    wheels = (WHEELS if a.full else WHEELS[:1]) if maturin else PURE_WHEEL
    out = {
        "python": "maturin" if maturin else "pure",
        "wasm": str((Path(a.npm) / "Cargo.toml").is_file()).lower(),
        "wheels": json.dumps(wheels),
    }
    text = "".join(f"{key}={value}\n" for key, value in out.items())
    print(text, end="")
    if target := os.environ.get("GITHUB_OUTPUT"):
        with open(target, "a", encoding="utf-8") as f:
            f.write(text)


def shown_versions(root: Path, folders: set[Path], names: set[str]) -> dict[str, str]:
    """Version numbers that readers see: install lines, sample output and the issue form."""
    install = "|".join(re.escape(n) for n in sorted(names))
    patterns = [
        rf'(?<![\w@/-])(?:{install}) = "=?({SEMVER})"',  # the Cargo line of a README
        rf'version\(\)\); // "({SEMVER})"',  # the samples of an npm README
        rf"\*\*Version:\*\* ({SEMVER})",
        rf'^\s*placeholder: "({SEMVER})"',  # the bug form
    ]
    files = {folder / "README.md" for folder in folders | {root}} | {root / ".github/ISSUE_TEMPLATE/bug.yml"}
    found = {}
    for path in sorted(f for f in files if f.is_file()):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for pattern in patterns:
                if m := re.search(pattern, line):
                    found[f"{path.as_posix()}:{number}"] = m[1]
    return found


def versions(a: argparse.Namespace) -> None:
    root, crate, python, npm = Path("."), Path(a.crate), Path(a.python), Path(a.npm)
    manifest = read_toml(crate / "Cargo.toml")["package"]
    package = json.loads((npm / "package.json").read_text("utf-8"))
    found = {
        (crate / "Cargo.toml").as_posix(): manifest["version"],
        (python / "pyproject.toml").as_posix(): read_toml(python / "pyproject.toml")["project"]["version"],
        (npm / "package.json").as_posix(): package["version"],
    }
    for path in (python / "Cargo.toml", npm / "Cargo.toml"):
        if path.is_file():
            found[path.as_posix()] = read_toml(path)["package"]["version"]
    if (lakefile := root / "proofs" / "lakefile.toml").is_file():
        found[lakefile.as_posix()] = read_toml(lakefile)["version"]
    for init in (python / "src").glob("*/__init__.py"):
        if m := re.search(r'^__version__ = "([^"]+)"', init.read_text(encoding="utf-8"), re.M):
            found[init.as_posix()] = m[1]

    cff = (root / "CITATION.cff").read_text(encoding="utf-8")
    m = re.search(r'^version: "?([^"\n]+)"?$', cff, re.M)
    found["CITATION.cff"] = m[1] if m else "(none)"
    released = re.search(r'^date-released: "?([^"\n]+)"?$', cff, re.M)
    log = re.search(r"^## \[(\d[^\]]*)\] - (\S+)", (root / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    found["CHANGELOG.md"] = log[1] if log else "(none)"
    found |= shown_versions(root, {crate, python, npm}, {manifest["name"]})

    expected = a.tag.removeprefix("v") if a.tag else manifest["version"]
    for where, version in found.items():
        print(f"{where}: {version}")
        if version != expected:
            problems.append(f"{where}: version {version}, expected {expected}")
    if log and released and log[2] != released[1]:
        problems.append(f"CHANGELOG.md is dated {log[2]} but CITATION.cff says date-released {released[1]}")

    # Every published package carries the licence texts; a copy must be the original, byte for byte.
    # A package with content under a second licence holds LICENSE-<id>.txt, a copy of LICENSES/<id>.txt
    # (a flat name: maturin takes it up as a licence file without being told, npm needs it in
    # "files"). What one package folder holds, package.json lists or a package's README names,
    # every package folder must hold: a copy deleted from one of them is then reported.
    folders = {crate, python, npm} - {root}
    second = {n for folder in folders for n in second_licences(str(folder))}
    second |= {n for n in package.get("files", []) if re.fullmatch(r"LICENSE-.+\.txt", n)}
    for readme in (folder / "README.md" for folder in folders):
        if readme.is_file():
            second |= set(re.findall(r"LICENSE-[A-Za-z0-9.-]+\.txt", readme.read_text(encoding="utf-8")))
    for folder in folders:
        copies = {folder / name: root / name for name in LICENCE_FILES}
        copies |= {folder / n: root / "LICENSES" / n.removeprefix("LICENSE-") for n in sorted(second)}
        for copy, original in copies.items():
            if not copy.is_file():
                problems.append(f"{copy.as_posix()} is missing: every published package carries {copy.name}")
            elif not original.is_file() or copy.read_bytes() != original.read_bytes():
                problems.append(f"{copy.as_posix()} differs from {original.as_posix()} of the repository")


def fetch(url: str) -> dict | None:
    """The JSON a registry gives for a package, or None when it has no such package."""
    agent = f"package-check (github.com/{os.environ.get('GITHUB_REPOSITORY', 'chethandvg/.github')})"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": agent}), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def names(a: argparse.Namespace) -> None:
    """A registry keeps a name for ever: before the first upload, each name is free or already ours."""
    crate, python, npm = Path(a.crate), Path(a.python), Path(a.npm)
    manifest = read_toml(crate / "Cargo.toml")["package"]
    ours = manifest["repository"].rstrip("/").lower()

    def same(url: object) -> bool:
        return isinstance(url, str) and url.lower().removeprefix("git+").removesuffix(".git").rstrip("/") == ours

    def report(registry: str, wanted: str, name: str, found: dict | None, urls: list) -> None:
        state = "free" if found is None else "ours" if any(same(u) for u in urls) else "TAKEN"
        print(f"{registry} {name}: {state}")
        if state == "TAKEN":
            similar = "" if name == wanted else f", and {registry} takes {wanted} for the same name"
            problems.append(f"{registry}: the name {name} belongs to another project ({urls}){similar}")

    found = fetch(f"https://crates.io/api/v1/crates/{manifest['name']}")
    report("crates.io", manifest["name"], manifest["name"], found, [found["crate"].get("repository")] if found else [])

    # PyPI answers for every `-`, `_`, `.` spelling of a name at once, but it also refuses a new
    # name that equals an existing one without them. npm refuses a new unscoped name that differs
    # from an existing one only in its punctuation.
    project = read_toml(python / "pyproject.toml")["project"]["name"]
    for spelling in dict.fromkeys([project, re.sub(r"[-_.]", "", project)]):
        found = fetch(f"https://pypi.org/pypi/{spelling}/json")
        urls = list((found["info"].get("project_urls") or {}).values()) if found else []
        report("PyPI", project, spelling, found, urls)
        if found:
            break  # the project exists: as ours it needs no new name, as another's it is refused

    package = json.loads((npm / "package.json").read_text("utf-8"))["name"]
    spellings = [package] if package.startswith("@") else [package, *(package.replace("-", s) for s in ("_", ".", ""))]
    for spelling in dict.fromkeys(spellings):
        found = fetch(f"https://registry.npmjs.org/{spelling.replace('/', '%2F')}")
        report("npm", package, spelling, found, [(found.get("repository") or {}).get("url")] if found else [])


def crate(a: argparse.Namespace) -> None:
    file = one_file(a.file)
    with tarfile.open(file) as t:
        names = set(t.getnames())
        top = next(iter(names)).split("/")[0]
        manifest = tomllib.loads(t.extractfile(f"{top}/Cargo.toml").read().decode("utf-8"))
    print(f"{file.name}: {len(names)} files, {file.stat().st_size} bytes")
    # The texts of further licences (LICENSES/ of the crate's folder) belong in the crate too.
    further = sorted(f"LICENSES/{p.name}" for p in Path(a.source, "LICENSES").glob("*.txt")) if a.source else []
    need(names, [f"{top}/{n}" for n in ("README.md", "src/lib.rs", *LICENCE_FILES, *further)], file.name)
    package = manifest["package"]
    if f"{package['name']}-{package['version']}" != top:
        problems.append(f"{file.name}: the manifest names {package['name']} {package['version']}")
    for key in ("description", "license", "repository", "readme"):
        if not package.get(key):
            problems.append(f"{file.name}: Cargo.toml has no {key}")
    tables = [manifest, *manifest.get("target", {}).values()]
    for table in tables:
        for kind in ("dependencies", "dev-dependencies", "build-dependencies"):
            for name, dep in table.get(kind, {}).items():
                if isinstance(dep, dict) and ({"git", "path"} & dep.keys() or "version" not in dep):
                    problems.append(f"{file.name}: {kind}.{name} does not come from crates.io")


def python_metadata(text: str, where: str) -> None:
    for field in ("Name", "Version", "License-Expression", "Requires-Python"):
        if not re.search(rf"^{field}: \S", text, re.M):
            problems.append(f"{where}: the metadata has no {field}")


def lowest_pins(metadata: str) -> list[str]:
    """`name==X.*` for every plain `name>=X` the package requires: the oldest release line it allows.
    Any other requirement (an upper bound, a marker, an extra) is left as the package states it, and named."""
    pins = []
    for requirement in re.findall(r"^Requires-Dist: (.+?)\s*$", metadata, re.M):
        if m := re.fullmatch(r"([A-Za-z0-9_.-]+)\s*>=\s*([0-9.]+)", requirement):
            pins.append(f"{m[1]}=={m[2] if m[2].count('.') else m[2] + '.0'}.*")
        else:
            print(f"not pinned to its oldest release line: {requirement}")
    return pins


def install_python(file: Path, metadata: str, a: argparse.Namespace) -> None:
    requires = [r for r in a.require if r] + (lowest_pins(metadata) if a.lowest else [])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        if not run([a.python or sys.executable, "-m", "venv", tmp]):
            return
        bins, exe = (Path(tmp) / "Scripts", ".exe") if os.name == "nt" else (Path(tmp) / "bin", "")
        python = bins / f"python{exe}"
        if not python.is_file():
            problems.append(f"{file.name}: the new environment has no interpreter at {python}")
            return
        version = subprocess.run([str(python), "--version"], capture_output=True, text=True).stdout.split()[-1]
        print(f"Python {version}", flush=True)
        if a.python_version and not version.startswith(a.python_version + "."):
            problems.append(f"{file.name}: the test ran on Python {version}, not on {a.python_version}")
            return
        oldest = re.search(r"^Requires-Python:.*?>=\s*(\d+\.\d+)", metadata, re.M)
        if a.python_version and (not oldest or oldest[1] != a.python_version):
            stated = oldest[1] if oldest else "no lower bound"
            problems.append(f"{file.name}: tested on Python {a.python_version}, but Requires-Python starts at {stated}")
            return
        if not run([str(python), "-m", "pip", "install", "--quiet", *requires, str(file.resolve())]):
            return
        if a.tests:
            # pytest's own command, not `python -m pytest`: that would put this folder on the
            # import path, where a source folder could stand in for the installed package.
            run([str(bins / f"pytest{exe}"), a.tests, "-q", "-p", "no:cacheprovider"])


def sdist(a: argparse.Namespace) -> None:
    file, metadata = one_file(a.file), ""
    with tarfile.open(file) as t:
        names = set(t.getnames())
        top = file.name.removesuffix(".tar.gz")
        wanted = ("PKG-INFO", "pyproject.toml", *LICENCE_FILES, *second_licences(a.source))
        need(names, [f"{top}/{n}" for n in wanted], file.name)
        if f"{top}/PKG-INFO" in names:
            metadata = t.extractfile(f"{top}/PKG-INFO").read().decode("utf-8")
            python_metadata(metadata, file.name)
    print(f"{file.name}: {len(names)} files, {file.stat().st_size} bytes")
    if a.install and not problems:
        install_python(file, metadata, a)


def wheel(a: argparse.Namespace) -> None:
    file, licences = one_file(a.file), (*LICENCE_FILES, *second_licences(a.source))
    with zipfile.ZipFile(file) as z:
        names = set(z.namelist())
        info = {n.split("/")[0] for n in names if n.split("/")[0].endswith(".dist-info")}
        if len(info) != 1:
            sys.exit(f"{file.name}: expected one .dist-info folder, found {sorted(info)}")
        (info,) = info
        need(names, [f"{info}/licenses/{n}" for n in licences], file.name)
        metadata = z.read(f"{info}/METADATA").decode("utf-8")
    python_metadata(metadata, file.name)
    for name in licences:
        if not re.search(rf"^License-File: {re.escape(name)}$", metadata, re.M):
            problems.append(f"{file.name}: the metadata does not list {name} as a licence file")
    # name-version-python-abi-platform.whl. One wheel per platform serves every Python version only
    # if it is built for the stable ABI; PyPI refuses a plain linux tag; and a Linux wheel must
    # carry the glibc tag that the READMEs promise.
    interpreter, abi, platform = file.stem.split("-")[-3:]
    tags = platform.split(".")
    if any(tag.startswith("linux_") for tag in tags):
        problems.append(f"{file.name}: the platform tag {platform} holds a plain linux tag, which PyPI refuses")
    if any("linux" in tag for tag in tags) and not any(tag.startswith(GLIBC_TAGS) for tag in tags):
        problems.append(f"{file.name}: a Linux wheel must be tagged manylinux_2_17 (glibc 2.17), not {platform}")
    if platform != "any" and (abi != "abi3" or not interpreter.startswith("cp3")):
        problems.append(
            f"{file.name}: a compiled wheel must be for the stable ABI (cp3x-abi3), not {interpreter}-{abi}"
        )
    print(f"{file.name}: {len(names)} files, {file.stat().st_size} bytes")
    if a.install and not problems:
        install_python(file, metadata, a)


def export_targets(node: object) -> set[str]:
    if isinstance(node, str):
        return {node}
    if isinstance(node, dict):
        return set().union(*(export_targets(v) for v in node.values()))
    return set()


def npm(a: argparse.Namespace) -> None:
    file = one_file(a.file)
    with tarfile.open(file) as t:
        names = set(t.getnames())
        package = json.load(t.extractfile("package/package.json"))
        web = t.extractfile("package/pkg/web/package.json").read() if "package/pkg/web/package.json" in names else b"{}"
    print(f"{file.name}: {len(names)} files, {file.stat().st_size} bytes")
    if package.get("private"):
        problems.append(f"{file.name}: package.json is marked private, so npm will refuse it")
    for key in ("name", "version", "description", "license", "repository"):
        if not package.get(key):
            problems.append(f"{file.name}: package.json has no {key}")
    # npm's provenance check compares this address with the repository that runs the release.
    repo, url = os.environ.get("GITHUB_REPOSITORY"), (package.get("repository") or {}).get("url")
    if repo and url != f"git+https://github.com/{repo}.git":
        problems.append(f"{file.name}: repository.url is {url}, expected git+https://github.com/{repo}.git")
    exports = package.get("exports")
    targets = export_targets(exports) | {package[k] for k in ("main", "types") if k in package}
    if not targets:
        problems.append(f"{file.name}: package.json has neither exports nor main")
    need(names, sorted(f"package/{t.removeprefix('./')}" for t in targets if "*" not in t), file.name)
    need(names, [f"package/{n}" for n in ("README.md", *LICENCE_FILES, *second_licences(a.source))], file.name)
    source = any(t.removeprefix("./").startswith("src/") for t in targets)
    strays = [n for n in sorted(names) if NPM_STRAYS.search(n.removeprefix("package/src/") if source else n)]
    problems.extend(f"{file.name}: {n} has no place in a published package" for n in strays)
    # The browser build is an ES module in a package that is not one: its folder has to say so,
    # or TypeScript and older Node versions read its files as CommonJS.
    if isinstance(exports, dict) and "./web" in exports and json.loads(web).get("type") != "module":
        problems.append(f'{file.name}: pkg/web/package.json must hold {{"type": "module"}}')
    if a.install and not problems:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            (Path(tmp) / "package.json").write_text('{"private": true}\n', encoding="utf-8")
            shutil.copyfile(HERE / "smoke.mjs", Path(tmp) / "smoke.mjs")
            npm_cmd = shutil.which("npm") or "npm"
            if run([npm_cmd, "install", "--no-audit", "--no-fund", str(file.resolve())], cwd=Path(tmp)):
                run([shutil.which("node") or "node", "smoke.mjs", package["name"]], cwd=Path(tmp))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    for name, func in (("plan", plan), ("versions", versions), ("names", names)):
        p = sub.add_parser(name)
        p.set_defaults(func=func)
        p.add_argument("--crate", default=".")
        p.add_argument("--python", default="bindings/python")
        p.add_argument("--npm", default="bindings/wasm")
        p.add_argument("--full", action="store_true")
        p.add_argument("--tag", default="")
    for name, func in (("crate", crate), ("sdist", sdist), ("wheel", wheel), ("npm", npm)):
        p = sub.add_parser(name)
        p.set_defaults(func=func)
        p.add_argument("file")
        p.add_argument("--source", default="")
        p.add_argument("--install", action="store_true")
        p.add_argument("--tests")
        p.add_argument("--require", action="append", default=[])
        p.add_argument("--python", default="")
        p.add_argument("--python-version", default="")
        p.add_argument("--lowest", action="store_true")
    argv = sys.argv[1:]
    a = ap.parse_args(shlex.split(os.environ["PACKAGE_CHECK_ARGS"]) if argv == ["@env"] else argv)
    a.func(a)
    for line in problems:
        print(f"::error::{line}" if os.environ.get("GITHUB_ACTIONS") else f"PROBLEM: {line}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

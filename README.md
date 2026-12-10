# Shared CI and settings for Frequencies of Life

This repository holds what every [Frequencies of Life](https://chethandvg.github.io/frequencies-of-life/) repository reuses: one copy of each CI workflow, the site address, and the registry of repositories. Code is written once here and called everywhere else, so a fix in one place reaches every repo.

## Reusable workflows

Call a workflow from another repo with `uses: chethandvg/.github/.github/workflows/<file>@v1`.

| Workflow | What it does |
|---|---|
| [`rust-ci.yml`](.github/workflows/rust-ci.yml) | `cargo fmt`, `clippy -D warnings` and tests on Linux and Windows |
| [`py-bindings-ci.yml`](.github/workflows/py-bindings-ci.yml) | Builds the PyO3 bindings with maturin and runs their golden-vector tests |
| [`wasm-ci.yml`](.github/workflows/wasm-ci.yml) | Builds the WebAssembly bindings and runs their golden-vector tests in Node |
| [`python-ci.yml`](.github/workflows/python-ci.yml) | Ruff lint and pytest across Python versions, for pure-Python packages |
| [`lean-check.yml`](.github/workflows/lean-check.yml) | Builds the Lean 4 proofs with the Mathlib cache, rejects `sorry` and non-standard axioms, and checks that every proved claim names a real theorem |
| [`claims-verify.yml`](.github/workflows/claims-verify.yml) | Validates `claims.yaml`, resolves every DOI and PMID (failing on retractions), checks cross-repo claim dependencies, and keeps the README claims table current |
| [`license-check.yml`](.github/workflows/license-check.yml) | Dependency licence policy: permissive licences only, no GPL or AGPL |
| [`site-url-check.yml`](.github/workflows/site-url-check.yml) | Fails if a file links to the site under an old address |
| [`package-build.yml`](.github/workflows/package-build.yml) | Builds what a release publishes and checks it first: the crate is built from its packaged form; each wheel and the source package are installed alone and the Python tests run against them (one wheel also on the oldest Python the package supports, with the oldest release line of each dependency it declares); the npm package is installed alone and loaded. ci runs it with the Linux x86-64 wheel; a release adds Linux arm64, macOS (Intel and Apple silicon) and Windows x86-64, and asks the three registries whether each package name is free or already the repository's |
| [`release.yml`](.github/workflows/release.yml) | Checks that every version field matches the tag, publishes the GitHub release (Zenodo archives it and mints a DOI) and asks Software Heritage to archive the source |
| [`pages-deploy.yml`](.github/workflows/pages-deploy.yml) | Builds a static site with Node and deploys it to GitHub Pages |

Versions: `@v1` always points to the latest compatible release. Breaking changes get a new major tag.

## Actions

Steps that several workflows share. Use one with `uses: chethandvg/.github/actions/<name>@v1`.

| Action | What it does |
|---|---|
| [`package-check`](actions/package-check) | Runs [`package_check.py`](actions/package-check/package_check.py): the version fields and the version numbers shown in the READMEs agree, each package folder has the licence files, and a built crate, wheel, source package or npm package holds what it should; a wheel, a source package or an npm package can also be installed alone and tried. The same script runs on a developer's machine |
| [`wasm-toolchain`](actions/wasm-toolchain) | Installs Rust with the wasm32 target and the wasm-bindgen CLI at the version the bindings pin |
| [`publish-crate`](actions/publish-crate) | Publishes a crate to crates.io unless that version is there already (then it warns and uploads nothing), with a token or through trusted publishing |
| [`publish-npm`](actions/publish-npm) | Publishes a built npm package with a provenance statement unless that version is there already (then it warns and uploads nothing), through trusted publishing or with a token |

### Publishing to the registries

A repository's own `release.yml` runs on a version tag. It first runs the repository's whole ci, with `package-build.yml` building the wheel for every platform (five for a compiled package, one for a pure Python package). Then it uploads to PyPI, to npm and to crates.io, one after the other, and only then calls the shared `release.yml` for the GitHub release. PyPI comes first because it checks the most about a package, and crates.io last because it can take nothing back: if an upload fails, nothing after it has been uploaded, and the failed job can be run again once the cause is fixed (when the fix is in a shared workflow of this repository, start a new run by hand on the tag instead: a re-run keeps the workflow files of its first attempt). The three upload jobs stay in the repository's file: PyPI's trusted publishing does not accept a job that lives in a reusable workflow, and npm checks the calling workflow's file name. A manual run of that workflow on a branch checks and builds everything and uploads nothing.

- **PyPI** needs no token: a trusted publisher (repository, `release.yml`, environment `release`) is registered for the project, before its first release as a pending publisher. An account can hold three pending publishers at a time; one is used up when its project's first upload creates the project. PyPI refuses a project name that is too similar to an existing one: the same once `-`, `_` and `.` are removed and l, i, 1 and o, 0 are taken for one another (`signal-core` is refused because `signalcore` exists). The name check of `package-build.yml` asks for the spelling without punctuation only, so registering the pending publisher is the real test of a new name: do it before anything is written or published under that name.
- **crates.io** needs an API token for a crate's first release (repository secret `CARGO_REGISTRY_TOKEN`, with the scopes publish-new and publish-update). Once the crate exists, set a trusted publisher for it and delete the secret.
- **npm** needs an access token for a package's first release (repository secret `NPM_TOKEN`): a granular token that may read and write all the account's packages, a name outside the account's scope included, and that bypasses two-factor authentication, valid until the last package is out. The token must belong to the npm user or organisation that owns the scope in the package names: npm says a scoped name is free whoever owns the scope, so the name check cannot see a wrong account. A new trusted publisher on npm expires unless it publishes within two days, so set it shortly before the package's next release and keep a valid token until that release has gone through.
- crates.io accepts five new crates at once from one account and then one every ten minutes; new versions of existing crates are limited far less. If an upload is refused for that reason, wait and run the failed job again.
- Push a version tag only when ci, proofs and hygiene are green on that commit. Never move a version tag once an upload job has run: a registry keeps what it got under that version, so publish a new patch version instead.

## Settings and data

| File | Purpose |
|---|---|
| [`site.json`](site.json) | The single source of the site address (`site_url`). Builds and checks read it; changing it is the only edit a domain switch needs. |
| [`registry.json`](registry.json) | Every repository in the project, with its layer, licence, claim prefix and dependencies, and for a published library its package names on crates.io, PyPI and npm (`packages`, with the keys `crates`, `pypi` and `npm`), from which the hub shows the install lines; `dev_packages` lists the keys whose package is installed as a development dependency, such as a test runner; `project_site: true` marks a repository that serves its own GitHub Pages site at `/<name>/` under the site address, which the hub links to and never builds over. The hub site and the claims checks read it. |
| [`scripts/switch-domain.py`](scripts/switch-domain.py) | Rewrites old site links across all local repos when the site moves to a custom domain |

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

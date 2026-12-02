# Testing strategy and quality gates

[← Maintainer handbook](../README.md) · [Local setup](../getting-started/setup.md) · [Architecture](architecture.md) · [Contributing](../../../CONTRIBUTING.md)

Test observable behavior and failure boundaries that affect users or canonical state, rather than incidental markup. Tests run offline with synthetic data by default. No normal gate requires source authorization, production data, or a running production service.

## What earns a test

| Risk | Contract | Best layer |
|---|---|---|
| Wrong roles published | Acceptance plus adjacent rejection cases; type/seniority/category/cycle/date/geography boundaries | Parameterized classifier and parser units |
| Valid history lost | Search failure isolation, absence safety, confirmations, reopening, stale evidence and monotonic timestamps | Repository + pipeline integration on migrated SQLite |
| Schema drift | Fresh/repeat upgrades, representative prior rows, preserved provenance, foreign keys and CHECK constraints | Migration integration and ORM comparison |
| Public/private data mixed | Explicit allowlists; CSV formula neutralization; JSON/schema/metadata hashes; URL-ID agreement | Python serialization contracts + HTTP API/download integration |
| Broken recovery | WAL-aware backup, manifest integrity, fail-closed restore, immutable release and atomic pointer | Snapshot integration + Linux shell tests |
| Silent collection drift | Large volume/acceptance shifts, empty searches, disappearing categories, parser field gaps, and country-mix changes | Pure data-quality analysis tests + bounded SQLite-baseline integration |
| Browser choices lost | Versioning, corruption, pruning, visit boundaries, storage denial, reloads and tab interaction | Pure state units + browser journeys |
| Divergent URLs/data | Filters, recency boundaries, deterministic sort/pagination, history, equivalent-query ETags | Shared-helper units/properties + HTTP/browser contracts |
| Inaccessible key actions | Keyboard save/apply/hide/restore, focus recovery, usable mobile scrolling, clear empty states | Playwright + axe |
| Deployment assumptions broken | Read-only mount, runtime origin, production headers, fixed downloads, standalone startup | Docker smoke + production build + Lighthouse |
| Docs leak private files | Public staging allowlist, symlink rejection, generated ownership, source/rendered links | Offline tooling tests + strict docs build |

Keep regressions near their owner. Assert resulting state and public responses rather than exact private helper calls, CSS classes, column widths, or generic framework behavior. Do not add tests solely for colours, icons, button presence, prose wording, or visual alignment. Keep interaction tests when they prove a real action, persisted state, privacy, recovery, keyboard access, or accessibility; an ARIA state alone does not prove the action changed the data. Do not delete useful failure-path tests merely to lower the count. Coverage is a backstop, not a substitute for evidence-boundary tests.

### Reviewing existing tests

Evaluate a test by the regression it detects, not whether it was AI-assisted or how much code it contains:

- Compare its stated contract with the owner implementation, fixtures, and neighboring tests before keeping, refactoring, or removing it.
- Challenge the assertion with a plausible wrong implementation in a disposable copy. First run an unchanged control; import or setup failures do not prove that a mutation was detected.
- Make competing outcomes distinguishable: force reversed async completion, isolate each searchable field, include offset timestamps that cross a UTC date boundary, and sort multiple distinguishable rows rather than a single saved item.
- Make negative fixtures valid apart from the selected defect, and check the intended failure category. Malformed JSON must not let a test pass when the encoding, content-type, or size guard it claims to protect is missing.
- Assert complete allowlists and actual row multiplicity where privacy or publication accuracy requires them. Do not let partial matches, deduplication, or datetime instant equality hide extra data or missing normalization.
- Remove a case only when remaining coverage protects the same boundary. Exact fixture duplicates and simpler examples subsumed by a boundary matrix do not need separate tests. A forbidden file extension does not need a second symlink case when the extension matrix rejects it and an allowed-extension symlink test protects against content leakage.
- Keep filter truth tables in shared-helper tests and representative control/history/sorting journeys in the browser. Do not add browser scenarios for every combination or freeze the incidental order in which search fields are concatenated.

Keep mutation probes offline and disposable; do not weaken production behavior, source-access interlocks, or quality thresholds to make tests pass. Mutation checks supplement contract review and coverage, rather than becoming a target test count.

## Suite map

The source-adjacent [test inventory and review](https://github.com/simonesiega/european-tech-opportunities-2027/blob/main/tests/TEST.md) identifies Python and website tests, their protected contracts, parameterized boundaries, fixtures, and platform requirements. Update it when adding, removing, moving, or changing a test's purpose.

- `tests/unit/`: classifier, transport, parser, config, serialization, snapshots, tooling and migration contracts. Shell tests use fake SSH/SFTP against disposable files.
- `tests/integration/`: CLI, repository, pipeline, availability, data-quality baseline persistence and README lifecycle behavior.
- `tests/benchmarks/`: offline parsing and full classifier decisions; compare only equivalent environments.
- `site/tests/unit/`: URL/API/state/serialization helpers, seeded bounded `fast-check` query-parser properties, and isolated startup/tooling regressions.
- `site/tests/e2e/`: HTTP contracts and representative browser journeys against synthetic SQLite and exports, including axe scans.

Do not use component string snapshots as substitutes for interaction tests. In particular, “button contains label” assertions do not demonstrate that saving persists, keyboard focus survives, or a private ID stays off the network.

## Validation paths

Run the smallest focused check first, then every affected gate. Commands below run from the repository root unless shown otherwise.

### Python and documentation

```bash
uv sync --frozen --dev
uv lock --check
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests scripts
uv run pytest -m "not live and not performance" --cov \
  --cov-report=term-missing \
  --cov-report=xml:quality-reports/coverage.xml \
  --cov-report=json:quality-reports/coverage.json \
  --cov-report=html:quality-reports/coverage-html
uv run python scripts/docs/coverage_docs.py
uv run python scripts/database/check_migrations.py
uv run python scripts/docs/check_docs.py
uv run --frozen python scripts/docs/lint_docs.py
uv run --frozen --group docs python scripts/docs/build_docs.py
uv run --frozen --group docs python scripts/docs/check_built_docs.py
git diff --check
```

Strict mypy uses SQLAlchemy's native `Mapped` annotations; SQLAlchemy 2.1 no longer ships the legacy mypy plugin. The suite runs asynchronous work through `asyncio.run` and disables only AnyIO's unused auto-loaded pytest plugin, whose deprecated `CallSpec2` import fails under pytest 9.2. Warning-as-error handling remains enabled.

`make check` wraps this gate; `make coverage` refreshes the coverage table here. CI uses `scripts/docs/coverage_docs.py --check`, so refresh metrics after changing measured paths. [Documentation maintenance](documentation.md) owns the shared writing style, lint/build inputs, and generated regions. The documentation checks include diagram Markdown and the workflow, script, and test inventories; they do not regenerate the root README.

### Website validation

```bash
cd site
bun install --frozen-lockfile
bunx playwright install chromium
bun run ci
```

This runs Prettier, ESLint, strict TypeScript, the production Next.js build, Bun unit tests, and Playwright/axe against disposable synthetic state in `site/tests/e2e/.tmp/`. Browser tests use a separate development build directory. Site CI pins Ubuntu 24.04 so `ubuntu-latest` image transitions cannot silently change Playwright's APT dependency environment. System dependencies install once in a separate step with a ten-minute limit, without an inner timeout or retry that could leave a sudo-owned APT process holding the package lock. Browser downloads then have at most three attempts of 180 seconds each, a ten-second forced-termination grace period, and 10/20-second backoffs. Both steps remain mandatory; failure stops the job before application checks. Infrastructure failures are not successful application checks.

Status fault-injection tests start the built standalone server on loopback port `3101` with a temporary fixture copy outside the development server's watched directories. Cases restore their own changes and run sequentially without skipping independent tests after a failure. Linux also exercises release cutover and missing-pointer rejection. Run `bun run build` before selecting these production tests with `test:e2e`; `bun run ci` already includes that build.

Focused examples:

```bash
uv run pytest tests/unit/test_classification.py tests/unit/test_linkedin.py -q
uv run pytest tests/integration/test_runner.py tests/integration/test_availability.py -q
cd site
bun run test:e2e -- --grep "shareable URL"
```

### Lighthouse and production build

After `bun run ci`, from `site/` in a POSIX shell:

```bash
OPPORTUNITIES_DATABASE_PATH="$(pwd)/tests/e2e/.tmp/opportunities.db" \
OPPORTUNITIES_PUBLIC_EXPORT_DIR="$(pwd)/tests/e2e/.tmp" \
CHROME_PATH="$(bun -e 'import {chromium} from "@playwright/test"; console.log(chromium.executablePath())')" \
  bun run lighthouse
```

Use native absolute paths on Windows. The Lighthouse configuration pins its child server to `127.0.0.1:3000`, ignoring inherited `HOSTNAME` and `PORT` values. It audits the built standalone homepage and indexable second page twice each. Thresholds: performance ≥0.80, accessibility/best practices/SEO ≥0.95, CLS ≤0.1, total blocking time ≤400 ms. Optional analytics endpoints are blocked. Filtered views are deliberately non-indexable and remain covered by Playwright/axe, not an inappropriate SEO threshold. Reports are ignored locally and retained seven days in CI on failure.

### Migrations, exports, and packaging

`scripts/database/check_migrations.py` upgrades an isolated database and compares ORM metadata to Alembic head. Migration tests also cover representative prior state; never rewrite applied history.

The integration suite generates README and CSV/JSON/metadata projections in temporary directories and validates them against migrated synthetic SQLite and the shared schema. API HTTP tests validate responses against the same schema. Never run `render` against an empty local database and commit the resulting product preview. With reviewed representative state only, use `opportunities render` followed by `opportunities validate`.

Run `uv build` for packaging, dependencies, entry points or public package metadata changes.

### Containers and security

```bash
docker compose config --quiet
docker compose build
docker compose run --rm opportunities --help
```

Run container checks only with disposable synthetic mounts; default Compose paths describe production topology. [Docker CI](../operations/automation.md#validation-workflows) adds Actionlint, zizmor, Hadolint, Trivy fixable high/critical scanning, production-target SPDX SBOMs, and migrated read-only site/export/header smoke tests. Main-only GitHub attestations bind the SBOM and build-evidence files to their workflow; [Containers and deployment](../operations/deployment.md#sbom-and-build-provenance) documents their scope and verification. Linux restore/deploy/release-pointer tests are skipped on Windows: run them in isolated Linux before release. A skipped test is not a pass.

CodeQL, Gitleaks, Dependency Review and Scorecard have distinct roles in [Automation](../operations/automation.md). Run available local dependency/static analysis too; disclose unfixed findings rather than suppressing them.

#### Development dependency overrides

`site/package.json` retains security overrides for transitive development dependencies, not new website runtime dependencies. Remove an override only when upstream selects a compatible fixed chain and the frozen install, full dependency audit, consumer regressions, website gate, and Lighthouse pass. Validate major-version overrides on the minimum supported Node.js version.

| Dependency | Pin and reason | Compatibility and regression boundary |
|---|---|---|
| `brace-expansion`, `tmp`, `uuid` | Patched versions support older tooling; minimatch 11 receives scoped `brace-expansion` `5.0.12`, while legacy consumers retain `1.1.21` | Preserve both brace-expansion APIs and `uuid`'s CommonJS API |
| `basic-ftp` | `6.2.4`; fixes [pathological Unix listings](https://github.com/advisories/GHSA-c475-qrg2-pj4r), [inherited MLSD fact names](https://github.com/advisories/GHSA-5pm8-86m8-9m6r), and [uncaught control-character errors](https://github.com/advisories/GHSA-r4jh-29pc-gfqr) | Preserve `get-uri`'s CommonJS client API, bound malformed listings, parse `__proto__` facts without crashing or FTP access, and retain v6's rejection of separate transfer hosts |
| `puppeteer-core` | `25.14.0`; removes `extract-zip`, affected by unpatched symlink traversal ([GHSA-jmr9-qjv8-65gv](https://github.com/advisories/GHSA-jmr9-qjv8-65gv), [GHSA-7pqw-9j4j-h8q3](https://github.com/advisories/GHSA-7pqw-9j4j-h8q3)) | Lighthouse's ESM and LHCI's CommonJS loaders must resolve the same working API without the extractor |
| Zod | `4.6.7`; [oversized collection validation before 4.6.6](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5) | Actual React Hooks and browser-protocol consumers reject oversized arrays before visiting elements; valid arrays still parse |
| `ip-address` | `10.7.4`; [malformed IPv6 denial of service](https://github.com/advisories/GHSA-rxp7-6hxx-x8q5) | Preserve SOCKS's exact IPv6 byte API and bound malformed zone parsing without network access |
| `body-parser` | `1.20.9`; [crash on compressed requests with trailing bytes](https://github.com/advisories/GHSA-27r3-jxmh-p828) | Keep Express on the compatible 1.x API, not 2.x |
| `fast-uri`, `qs` | `3.1.9`, `6.16.1`; URI normalization and comma-array serialization fixes | Exercise actual Ajv and body-parser consumers with safe and malformed inputs |
| `minimatch` | `11.0.8`; fixes [pattern preprocessing](https://github.com/advisories/GHSA-g3hv-75wg-m249), [quadratic wildcard-row compilation](https://github.com/advisories/GHSA-cf2h-pxjq-68xw), and [literal escaping](https://github.com/advisories/GHSA-c859-jr93-m5j4) | Scope to `@typescript-eslint/typescript-estree`; preserve brace expansion and literal matching. Legacy ESLint requires callable v3 and must not receive v11. |

The consumer tests use timeout-limited Node subprocesses, with memory limits for oversized-input cases. Keep using installed Chromium through `CHROME_PATH`: LHCI's optional `puppeteerScript` discovery assumes the older synchronous `executablePath` API and needs review before enabling it. If old installation artifacts leave `extract-zip` resolvable, recreate only `site/node_modules` with a frozen install; the regression deliberately detects that residue.

The nested minimatch override uses Bun lockfile format 3. Use pinned Bun `1.4.3` or the Dockerfile's `1.4.5`, not an older version that cannot read it.

### Benchmarks

```bash
uv run pytest tests/benchmarks --benchmark-only \
  --benchmark-json=quality-reports/benchmark.json
```

Two hot-path benchmarks cover guest search parsing and classification. They are trend evidence, not portable absolute performance promises. Run them for parser/classifier changes and repository-wide reviews.

## Coverage baseline

Branch-aware coverage measures classification, collection-level data-quality checks, collection orchestration, availability, and repository lifecycle logic. The configured combined threshold remains **85%**. Reports live in ignored `quality-reports/`; Python CI retains them for 30 days and publishes a job summary. This table is generated from the same report, not hand-maintained.

<!-- BEGIN PYTHON COVERAGE -->
| Metric | Current | Required |
|---|---:|---:|
| Combined statement and branch coverage | 99.2% | ≥ 85.0% |
| Branch coverage | 98.3% | Reported |
| Classifier branch coverage | 97.4% | Reported |
<!-- END PYTHON COVERAGE -->

## Fixtures and live tests

Use fixed UTC clocks, numeric synthetic IDs, temporary paths, injected clients, and minimal sanitized HTML. Preserve malformed/missing-field and challenge cases. Do not capture authenticated HTML, cookies, headers, or private browser state.

Collection workflows retain `data-quality-report.json` as a separate artifact. Its checks use synthetic offline tests; no normal validation job enables LinkedIn access. The report contains only aggregate counts, rates, search slugs, and check outcomes.

For non-live Python tests, `tests/conftest.py` clears inherited application and deployment settings, provides a temporary working directory and home, and rejects real HTTPX transports. Injected mock transports still exercise authorization, response bounds and retries. Use explicit repository paths for checked-in fixtures; do not rely on the caller's working directory or `.env`. The HTTPX guard is not a general socket or subprocess sandbox.

Linux shell tests use `tests/shell_helpers.py` to give subprocesses an environment allowlist, temporary home and working files, offline uv settings, and blocking SSH/SCP/SFTP fallbacks. Tests needing transport behavior provide fake binaries ahead of those blockers. Subprocess timeouts bound failures; lock tests synchronize on acquisition rather than sleeping and hoping the lock is held.

README validation workflow regressions also require Bash and `jq`; they skip when either tool is unavailable. They execute the checked-in workflow scripts with fake GitHub CLI calls and real `jq` filters against synthetic PR metadata and run records. They never dispatch workflows, push branches, merge PRs, or contact GitHub.

Live tests require the exact marker selection `-m live` plus both `OPPORTUNITIES_LIVE_TESTS=1` and `OPPORTUNITIES_LINKEDIN_CRAWL_AUTHORIZED=true`. Other marker expressions cannot enable them. These flags do not grant permission. Normal CI never enables them; an access challenge is a stop condition.

## Final review

Inspect `git status --short`, `git diff --check`, and the complete diff. Check generated-content boundaries, intentional lockfile changes, documentation, lifecycle safety, security, privacy, and all affected quality gates. The validation record should distinguish successful, failed, skipped, and unavailable checks, with their commands, environment requirements, and remaining risks.

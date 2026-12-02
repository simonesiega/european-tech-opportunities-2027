# GitHub workflows

[← Documentation home](../docs/README.md) · [Maintainer handbook](../docs/maintainers/README.md) · [Automation](../docs/maintainers/operations/automation.md) · [Repository scripts](../scripts/SCRIPT.md)

This inventory identifies GitHub Actions entry points, triggers, validation gates, and canonical-state operations. Application builds and reviewed dataset deployment are separate operations. The [automation guide](../docs/maintainers/operations/automation.md) owns setup, permissions, recovery, and deployment procedures.

Inspect runs in the repository's **Actions** tab. **PR** means pull request; **manual** means an authorized repository operator selects **Run workflow**. Scheduled times are UTC and may be delayed by GitHub.

## Checks for contributions

These checks help catch problems before a change is merged. They use test data rather than the live jobs database and do not collect listings from LinkedIn.

| Workflow | When it runs | What it checks |
|---|---|---|
| [Python CI](workflows/python-ci.yml) | PR, push to `main`, manual | Lockfile consistency, Python code quality, automated tests, test coverage, performance benchmarks, database upgrades, and generated-data validation. Also checks documentation links. |
| [Site CI](workflows/site-ci.yml) | PR, push to `main`, manual | Website code quality, the production build, browser behavior, accessibility, and Lighthouse scores on Ubuntu 24.04 with mandatory Playwright system dependency installation (once, with a ten-minute limit) followed by browser downloads (three bounded attempts for transient network failures). |
| [Docker CI](workflows/docker-ci.yml) | PR, push to `main`, manual | Workflow and container configuration, production-image builds, SPDX SBOMs and build evidence, and high/critical vulnerabilities with available fixes. Uploads evidence for 30 days and attests those files on `main`. Also verifies non-mutating default CLI startup, database access, downloads, dataset status consistency, redirects, and production security headers, including nonce-based script CSP. |
| [CodeQL](workflows/codeql.yml) | PR, push to `main`, Monday 05:31, manual | Potential security problems in Python and TypeScript. Results appear in GitHub code scanning. |
| [Gitleaks](workflows/gitleaks.yml) | PR, push to `main`, manual | Accidentally committed credentials and other secrets. Checks new commits on pushes and PRs, or the fetched history on manual runs. Sensitive finding values are redacted. |
| [Dependency Review](workflows/dependency-review.yml) | PR, manual on a README automation branch with `pull_request_number` | Newly introduced dependencies with known high/critical vulnerabilities, including development dependencies. Dispatched runs verify the README-only PR and its base/head commits. It does not audit every dependency already in the project. |
| [OpenSSF Scorecard](workflows/scorecard.yml) | Saturday 06:17, manual from `main` | Repository security and supply-chain practices. Publishes a public assessment and supported code-scanning findings; individual findings do not automatically block merging. |

If a check fails on your contribution, open its run in **Actions** and look for the failed step. For local test commands, see the [testing guide](../docs/maintainers/engineering/testing.md).

## Documentation

| Workflow | When it runs | What it does |
|---|---|---|
| [Documentation site](workflows/documentation.yml) | PR, push to `main`, manual | Checks Markdown, terminology, and local links, then builds the documentation. Successful runs on `main` publish it to GitHub Pages; PR runs only check the proposed changes. |
| [Documentation links](workflows/docs-links.yml) | Wednesday 06:41, manual | Checks links in the root Markdown files and documentation, including external websites. Individual LinkedIn job links are excluded because they can expire or reject automated checks. Runs separately from PR checks so external outages do not block contributions. |

## Listing updates and deployment

Maintainers use these workflows to update listings, verify backups, and publish reviewed data. Manual runs must use the `main` branch. Collection and availability checks require current permission to access LinkedIn; starting a workflow does not grant that permission.

| Workflow | When it runs | What it does |
|---|---|---|
| [Nightly full update](workflows/nightly.yml) | Daily cadence check at 04:23 UTC; full update every three days; manual | Audits due listings, then collects unless the audit stops source access. Manual `skip_availability=true` selects scrape only; schedules always audit. Saves a verified snapshot and proposes README changes. Full collections can merge after validation and configured review; eligible HTTP 429 partial audits or collections require manual review and merge. Retains public projections and, when scraping runs, an aggregate quality report. Does not deploy. |
| [Scrape jobs or deploy reviewed state](workflows/scrape.yml) | Manual | Normally collects listings and opens a README PR for manual review, without running a full availability check; collection runs retain a separate aggregate quality report. Selecting `deploy_to_vps=true` instead publishes already-reviewed data to the website without contacting LinkedIn. |
| [Check job availability](workflows/check-availability.yml) | Manual | Audits due stored listings without discovering new jobs. Deletes only confirmed unavailable listings. Eligible HTTP 429 partial results pass validation and snapshot verification before a manual-review README proposal; other source denials or mixed failures block publication. |
| [Add manually reviewed jobs](workflows/add-job.yml) | Manual, with `jobs_json` | Validates and adds a batch of 1–10 listings independently reviewed by a maintainer. Saves a snapshot and opens a dated README PR for manual review. Does not contact LinkedIn or deploy the website. |
| [Verify canonical state recovery](workflows/canonical-state-drill.yml) | Manual | Restores a database snapshot, checks it, and verifies that a newly published snapshot can be restored. Does not contact LinkedIn, but **does publish a snapshot**: it is not a dry run. Its optional `adopt_public_review_seal` mode proposes the initial README state-verification marker; `recover_readme_proposal` instead recreates a missing or closed state proposal for manual review. These mutually exclusive modes do not publish snapshots or deploy. |

Production audits should set `OPPORTUNITIES_AVAILABILITY_MAX_JOBS=100`; the built-in default and workflow fallback are 50. See [schedule and request limits](../docs/maintainers/operations/automation.md#schedule-and-concurrency) for configuration and queue behavior.

### How updates reach the website

1. An update workflow saves the new database state and proposes matching generated counts, review seals, and bounded previews in `README.md` and the five `docs/translations/README.<language>.md` files. Authored translation text remains unchanged.
2. The README PR goes through validation and review. Fully successful nightly collections can merge automatically if all configured requirements are met; partial collections and other listing updates require a manual merge.
3. After the matching PR is merged, a maintainer runs **Scrape jobs or deploy reviewed state** from `main` with `deploy_to_vps=true` to publish that data.

Merging a listing-update PR does not deploy the website automatically. The English README remains the reviewed-state barrier: if the saved data does not match it, further updates and deployment stop until the difference is resolved. For a missing or closed proposal, follow [README proposal recovery](../docs/maintainers/operations/automation.md#recover-a-missing-readme-state-proposal) rather than rerunning collection.

The downloadable files attached to dataset runs contain only the public README, CSV/JSON listings, and dataset metadata. They are available for 30 days and are **not database backups**. Collection workflows retain a separate aggregate-only quality report for 30 days; it contains no listing content. The live database is not uploaded to GitHub artifacts.

For setup, input examples, approvals, and recovery instructions, see the [automation guide](../docs/maintainers/operations/automation.md). Source-access requirements are explained in the [security policy](../SECURITY.md).

## Shared workflows

The listing workflows call these two `workflow_call` helpers. They are implementation boundaries, not independently dispatchable operator entry points.

| Workflow | What it does |
|---|---|
| [Reusable canonical-state processing](workflows/reusable-process-state.yml) | Restores verified state, migrates, runs selected updates, validates projections, and verifies snapshot publication. HTTP 429 partials follow the source-access policy; an audit partial skips scraping. The `collection_outcome` output reports full collection, partial audit or collection, or no collection. Partial handoffs require manual review. SQLite timestamps retain search and audit priority. Also handles recovery and deployment when requested. |
| [Reusable README pull request](workflows/reusable-readme-pr.yml) | Creates or updates a PR containing generated changes in the English README and five translations, restricted to an explicit six-path allowlist. Starts Python CI, Site CI, Docker CI, CodeQL, Gitleaks, Documentation site, and Dependency Review checks on that commit, then waits for their results before requesting any automatic merge. Partial outcomes use a labeled `-partial` branch and require manual review and merge, independently of caller auto-merge input. |

## Other GitHub features

These files support contributions and workflow setup but are not separate workflows you can run.

| File | Purpose |
|---|---|
| [Python setup action](actions/setup-python/action.yml) | Gives workflows a consistent Python environment and installs the project's locked dependencies. |
| [Dependabot](dependabot.yml) | Proposes weekly version updates for the Bun-managed website, Python, GitHub Actions, and Docker. Groups React/React DOM and their types, Next.js/its ESLint configuration, and CodeQL components to reduce incompatible partial upgrades. Does not change security-alert settings, merge, or deploy updates. |
| [Code owners](CODEOWNERS) | Identifies `@simonesiega` as the default reviewer for repository changes. Whether approval is required depends on the repository's review settings. |
| [Listing suggestion](ISSUE_TEMPLATE/add-position.yml) | Lets you suggest a public listing for review. Submitting an issue does not add it to the directory automatically. |
| [Bug report](ISSUE_TEMPLATE/bug-report.yml) | Helps you describe a problem, how to reproduce it, and the expected behavior. Use private reporting for security vulnerabilities, and never include credentials or private data. |
| [Feature request](ISSUE_TEMPLATE/feature-request.yml) | Helps you explain a user need, your proposed improvement, and any safety or compatibility concerns. |
| [Issue chooser](ISSUE_TEMPLATE/config.yml) | Offers the issue forms and links to private vulnerability reporting, documentation, and the Code of Conduct. |
| [PR template](pull_request_template.md) | Provides a checklist for explaining your changes, testing, and review considerations. |
| [Terminology rule](vale/styles/Project/Terminology.yml) | Checks consistent spellings such as GitHub, LinkedIn, SQLite, and Next.js in documentation. |
| [Directory-label rule](vale/styles/Project/DirectoryLabels.yml) | Checks that standalone Internship and New Grad headings match the names used in the directory. |

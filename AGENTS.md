# Notes for AI coding tools

These are the same rules as in [CONTRIBUTING.md](CONTRIBUTING.md), short enough to follow on every change.

- Before opening a pull request, run `scripts/format`, `scripts/lint`, `scripts/type_check` (mypy strict) and `scripts/test`; all must pass.
- A bug fix comes with a test that fails without the fix. Fake iCloud responses in tests should match what iCloud actually returns (see the recordings in `tests/vcr_cassettes`).
- Add one line under `## Unreleased` in `CHANGELOG.md`, after the existing lines, and document new or changed options in `docs/reference.md`.
- Fill in the pull request description from `.github/pull_request_template.md`, also when you create the pull request with `gh pr create --body` or the API, which don't add the template. Answer its three questions; a check fails when they're unanswered. Say which AI tool you used. Write the description, commit messages, comments and the `CHANGELOG.md` line in English.
- Use "Fixes #123" only when the change fully fixes that issue.
- Code that downloads, deletes (`--auto-delete`, `--delete-after-download`, `--keep-icloud-recent-days`, `--delete-list`) or prunes (`--prune-orphans`) gets extra careful review; keep such changes small and test every branch.

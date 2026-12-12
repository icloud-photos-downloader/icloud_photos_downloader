# Notes for AI coding tools

These are the same rules as in [CONTRIBUTING.md](CONTRIBUTING.md), short enough to follow on every change.

- Before opening a pull request, run `scripts/format`, `scripts/lint`, `scripts/type_check` (mypy strict) and `scripts/test`; all must pass.
- A bug fix comes with a test that fails without the fix. Fake iCloud responses in tests should match what iCloud actually returns (see the recordings in `tests/vcr_cassettes`).
- Add one line under `## Unreleased` in `CHANGELOG.md`, after the existing lines, and document new or changed options in `docs/reference.md`.
- Fill in the pull request description from `.github/pull_request_template.md`, also when you create the pull request with `gh pr create --body` or the API, which don't add the template. Answer its three questions; a check fails when they're unanswered. Say which AI tool you used. Write the description, commit messages, comments and the `CHANGELOG.md` line in English.
- A change to signing in, downloading, file names, deleting or pruning needs a test with a real iCloud account, shown in the description: the command, the log lines, and the files before and after, without email, tokens and cookies. Ask the person you work for to run it, and never make up a result. If the situation can't be triggered, say why and show a normal run with the branch. A yes or no alone fails the check.
- Use "Fixes #123" only when the change fully fixes that issue.
- Code that downloads, deletes (`--auto-delete`, `--delete-after-download`, `--keep-icloud-recent-days`, `--delete-list`) or prunes (`--prune-orphans`) gets extra careful review; keep such changes small and test every branch.

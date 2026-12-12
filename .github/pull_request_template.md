<!-- Thanks for contributing! The lines below help the review; delete what doesn't apply. Please write in English, so that every maintainer and user can read it. -->

## What and why

<!-- What does this change, and for which issue? Use "Fixes #123" only when it fully fixes the issue. -->

## Testing

- [ ] Tests added or updated (for a bug fix: a test that fails without this change)
- [ ] `scripts/test`, `scripts/lint` and `scripts/type_check` pass locally

**Tested against a real iCloud account?** <!-- Required for changes to signing in, downloading, file names, deleting or pruning: paste the command, the relevant log lines, and the files before and after. Leave out your email, tokens and cookies, and use a separate folder. If the situation can't be triggered, say why and show a normal run with this branch. For documentation, CI or tests only: "not applicable". A yes or no alone isn't enough. -->

## Checklist

- [ ] A line under `## Unreleased` in `CHANGELOG.md`
- [ ] New or changed options are documented in `docs/reference.md`

**Touches downloading, deleting (`--auto-delete`, `--delete-after-download`, `--keep-icloud-recent-days`, `--delete-list`) or `--prune-orphans`?** <!-- yes/no; these get an extra careful review -->

**AI tool used?** <!-- no, or which tool and how, e.g. "Claude Code wrote most of it; I reviewed and tested it". AI is welcome; please make sure you understand the change. -->

## Summary

<!-- One or two sentences: what does this change, and why? -->

## Related issue

<!-- Closes #123 — or "N/A" for patch-level fixes. -->

## Type of change

- [ ] Bug fix (non-breaking)
- [ ] New feature (non-breaking)
- [ ] Breaking change (config migration, schema, endpoint, or UI behavior)
- [ ] Docs only
- [ ] Refactor / internal cleanup

## Testing

<!-- How did you verify this works? (module run output, API calls, browser steps, tests added) -->

## Screenshots

<!-- Before/after for any UI change. Delete if N/A. -->

## Checklist

- [ ] Config schema updated if applicable (`backend/util/config.py`)
- [ ] Frontend builds cleanly (`cd frontend && npm run build`)
- [ ] No new `DAPS` references introduced (except intentional Drazzilb08 credit lines)
- [ ] Docs / wiki drafts updated if behavior or shape changed
- [ ] Title follows Conventional Commits (`feat: …`, `fix: …`); release-please writes the CHANGELOG from it, so leave `CHANGELOG.md` alone
- [ ] Each comment is one or two lines, and warns or points
- [ ] The tests ran, and each new test fails without the change
- [ ] The finished diff had the second review that `AGENTS.md` asks for

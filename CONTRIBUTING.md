# Contributing to CHUB

This page says where a change goes and what it needs before it is reviewed.

## Report a bug, or ask for a feature

- **A bug:** open an [issue](https://github.com/chodeus/chub/issues/new/choose) with the form that fits. The bug form
  asks for the CHUB version and the logs.
- **A security problem:** do not open a public issue. [SECURITY.md](SECURITY.md) says how to report it.
- **A feature:** open an issue first, and wait for an answer before you build it. A feature that does not fit the
  project can be turned down however good its code is.

## Send a change

1. Fork this repository and make your branch from `main`.
2. Make one change. The rules for code, comments and tests are in [AGENTS.md](AGENTS.md). They are the same for code
   written by hand.
3. Do the steps under **Before you open the pull request** in [AGENTS.md](AGENTS.md).
4. Open the pull request against `main`.

## After you open it

- CI runs the lint and the tests of the backend and the frontend, and builds the Docker image without publishing it.
  Fix a red check before you ask for a review.
- The maintainer reviews the pull request, with CodeRabbit's help. CodeRabbit uses the rules in
  [.coderabbit.yaml](.coderabbit.yaml). Fix each finding, or answer it and say why it does not apply.
- A merged change goes out in the next release.

## If you use an AI assistant

You may use one. It must follow [AGENTS.md](AGENTS.md). Many coding agents read that file by themselves; if yours does
not, tell it to read the file before it starts.

You answer for every line of the pull request. Read the whole diff before you open it. A pull request that nobody has
read (long comments, changes that nobody asked for, text that says more than the code does) is sent back before
anything else in it is reviewed.

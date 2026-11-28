# Security

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting
("Report a vulnerability" on the Security tab of this repository). We aim to reply
within 7 days.

## Scope notes

- Carbon API keys are read from the environment or a local config file and must never
  be committed. Release uses the minimum scopes it needs.
- Uploaded STEP files are parsed by OCCT. Treat files from untrusted sources with the
  same care as any other file parser input; run the API behind authentication.
- CI uses GitHub-hosted runners only. The project does not use self-hosted runners,
  because pull requests from forks of a public repository could run code on them.

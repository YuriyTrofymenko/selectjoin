# Security

## Reporting a vulnerability

Please report it privately through GitHub: open the repository's **Security** tab and
choose **Report a vulnerability**. Do not open a public issue for it.

Include what you ran, what happened, and what you expected. You will get a reply as
soon as the report has been read. SelectJoin is maintained by one person, so there is
no guaranteed response time.

## What to expect from the tool

- It generates SQL and never connects to a database or reads credentials.
- Loading a project imports that project's Python files. Run it only on projects you
  trust, as you would with any Python code. `selectjoin diff --against REF` also loads
  the project as it was at that git ref.
- `selectjoin serve` listens on `127.0.0.1` only and answers only requests addressed to
  `127.0.0.1` or `localhost`.
- Exports refuse SQL or descriptions that the target tool would run as a template.

## Supported versions

Only the latest release receives fixes.

# Security rules for AI coding assistants

Based on the OpenSSF [Security-Focused Guide for AI Code Assistant Instructions](https://best.openssf.org/Security-Focused-Guide-for-AI-Code-Assistant-Instructions). Follow the OWASP Top 10.

- Treat every request field, file, model reply, database value and web result as untrusted. Check type, length and format.
- Put new routes on the `private` router and load records with `security.owned`. `test_security.py` fails for a route without sign-in.
- Never build SQL from input. SQL written by the model must pass `validate_sql` and run with a read-only role.
- Before the server opens an address someone supplied, check it with `check_source_url` or `is_public_host`.
- Read uploads with `security.read_upload`. Redraw images with `clean_image`; never accept SVG.
- Escape text and check colours before putting them in exported HTML. Never use `dangerouslySetInnerHTML`.
- Never put keys, passwords, databases or real personal data in code, logs, tests or commits. Sample data must be made up.
- Show visitors a plain error; write details to the log without secrets.
- Never use `eval`, `exec`, `pickle` or `shell=True`.
- Before adding a package, check that it exists, is maintained and is needed. Pin its version. Pin GitHub Actions to a commit.
- Add a negative test for each security-relevant change, run the tests, then review your own change for problems before finishing.

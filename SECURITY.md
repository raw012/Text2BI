# Security

## Report a problem

Please use **Security → Report a vulnerability** on this repository's GitHub page. Don't open a public issue. Include the steps to reproduce it and what an attacker could do.

## What is checked

The app was reviewed against the [OWASP Top 10 (2025)](https://owasp.org/Top10/2025/). This is a self-review, not a certification or an outside audit.

| OWASP category | What the app does | Checked by |
|---|---|---|
| A01 Broken access control | Every data route needs a signed-in account and checks the owner; database imports and logos can't reach internal addresses | `test_security.py` |
| A02 Security misconfiguration | Content Security Policy and other headers; API docs off by default; no default database password; containers listen on this computer only | `test_security.py`, CI |
| A03 Software supply chain failures | Pinned packages, GitHub Actions pinned to a commit, weekly Dependabot updates, `pip-audit` and `npm audit` | CI |
| A04 Cryptographic failures | Passwords hashed with PBKDF2-SHA256 (600,000 rounds); session tokens stored as hashes; live database credentials kept in AWS Secrets Manager; people's AI keys encrypted (with KMS on AWS), tied to their account and never shown again | `test_security.py`, `test_ai_access.py` |
| A05 Injection | Generated SQL is parsed and limited to one read-only `SELECT` on approved tables; exported pages escape text and colours | `test_live_sql.py`, `test_security.py` |
| A06 Insecure design | Limits on file size, file count, database connections and AI runs; logos are redrawn so only pixels remain; a daily token limit for the shared AI key; the online demo has no database connections and deletes data after 7 days | `test_security.py`, `test_ai_access.py` |
| A07 Authentication failures | Limits on failed sign-ins and new accounts; 10-character passwords; session cookies hidden from scripts | `test_security.py` |
| A08 Software or data integrity failures | Lock files; changes sent from other sites are refused | `test_security.py` |
| A09 Logging and alerting failures | Server errors are logged. There is no automatic alerting yet | Review |
| A10 Mishandling of exceptional conditions | Visitors see a plain message; driver and parser details stay in the log | `test_security.py` |

## Known limits

- Without AWS, the file that unlocks stored AI keys (`AI_KEY_FILE`) is on the same server as the app. On AWS, KMS holds the key that unlocks them, never hands it out and logs every use. Either way, someone who controls a running server can use the keys it can unlock, so save a key with a spending limit.
- With Redis, all API machines share request limits. Without it they are kept in memory, so they reset when the API restarts and assume one API process.
- Accounts have no email check or password reset yet. Set `ALLOW_SIGNUP=false` once your own accounts exist.
- Database hosts are checked before connecting. A host that changes its address in between could still slip through, so also restrict outgoing traffic in production.
- Logo files can be opened by anyone who has their random address.

# Security

The status at the top of the [README](README.md) says what Nomon holds on chain today. Reports are welcome at every stage, above all about the rules in `spec/`.

**In scope:** the rules, the sandbox and everything that reads files from outside, the handling of keys, and the site. **Supported:** the latest commit on `main`; from the first release on, the versions listed in the release notes.

## How to report

Please report privately through GitHub: the tab **Security and quality**, then **Advisories**, then **Report a vulnerability**, or [the form itself](https://github.com/beautifulrem/nomon/security/advisories/new). Only the maintainer can read it. The form needs a GitHub account and is the only private channel: we have no mail address for reports yet. Do not open a public issue for something that can be exploited.

Say what an attacker gains, how to reproduce it, and which commit you looked at.

## What happens then

| Step | At the latest |
|---|---|
| A first answer from a person | 48 hours after your report |
| Our judgement: can we reproduce it, and how serious is it | 7 days after your report |
| A fix on `main`, if somebody could take rewards, change a score, leave the sandbox or read a key | 7 days after we have reproduced it |
| A fix on `main` for anything else | 30 days after your report |
| A public advisory, with credit unless you prefer not to be named | 14 days after the fix |

If we miss a date, we tell you why in the report. If there is no fix 90 days after your report, you are free to publish what you found.

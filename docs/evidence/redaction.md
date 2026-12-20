# Redaction in Evidence Packs

Default redaction uses patterns. Check the final excerpts, metadata and citations for private material, including anything the patterns miss.

## What is Redacted?

1. **Absolute Paths**: E.g., `/Users/name/projects/` or `C:\Users\` are replaced with `[REDACTED_PATH]`.
2. **Emails**: Replaced with `[REDACTED_EMAIL]`.
3. **API Keys & Tokens**: Long tokens and matching access key patterns use `[REDACTED_TOKEN]` or `[REDACTED_AWS_KEY]`.
4. **Phone Numbers**: Replaced with `[REDACTED_PHONE]`.

## Disabling Redaction

If you are generating a pack strictly for internal personal use, you can bypass redaction:

```bash
zurvan evidence build --topic "internal review" --no-redact
```

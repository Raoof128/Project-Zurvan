# Publication safety

The exporter scans the rendered content for several absolute path patterns, email addresses, token-like assignments and raw directory references. These pattern checks can miss sensitive material. The CLI has no email exception flag. Keep the safety checks active and resolve findings at the source.

Review all excerpts, metadata, identifiers, paths, archive members and project names for the intended audience. Keep outputs in a private directory and verify authorization before sharing. A successful validation alone cannot establish that the contents are safe to disclose.

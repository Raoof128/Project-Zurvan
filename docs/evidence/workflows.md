# Evidence pack review

1. Confirm project scope and build the pack in a private environment. Replace `example-a` with a registered project.
   ```bash
   zurvan evidence build --topic "security architecture" --graph --include-policy-radar --projects example-a
   ```
2. Substitute the returned identifier. Check the manifest, sources and redaction settings.
   ```bash
   zurvan evidence inspect PACK_ID
   ```
3. Export locally and inspect the generated file for private information. Confirm the destination and authorization before sharing.
   ```bash
   zurvan evidence export PACK_ID --format markdown
   ```

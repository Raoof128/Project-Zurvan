import os
import re
from pathlib import Path

def get_publications_dir(*, create: bool = True) -> Path:
    config_dir = Path(os.environ.get("ZURVAN_CONFIG_DIR", Path.home() / ".zurvan"))
    pubs_dir = config_dir / "publications"
    if create:
        pubs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    return pubs_dir

def check_publication_safety(content: str, allow_emails: bool = False, *, encoded: bool = False) -> list[str]:
    failures = []
    
    from scripts.review_audit import _check_secrets

    # Use exactly the same path and token semantics for rendered output.
    for issue in _check_secrets(content, encoded=encoded):
        if not (allow_emails and issue.startswith("Email address")):
            failures.append(f"Blocked: {issue}")

    # Block raw/ references
    if re.search(r'\braw/', content):
        failures.append("Blocked: 'raw/' reference detected in content.")
        
    return failures

//! Deterministic Z3a.1 rules. Record all matches, even after finding the
//! winning rule. Only an allow-listed decision page counts as a slug.
use crate::text::py_isspace;
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

#[derive(Debug, Default)]
pub(super) struct Route<'a> {
    pub class: &'static str,
    pub rules: Vec<&'static str>,
    pub keys: Vec<String>,
    pub literal: Option<&'a str>,
    pub claim: bool,
}

macro_rules! pattern {
    ($name:ident, $pattern:literal) => {
        static $name: LazyLock<Regex> =
            LazyLock::new(|| Regex::new($pattern).expect("fixed planner pattern"));
    };
}
pattern!(CLAIM, r"\b(?:clm_[0-9a-f]{16}|claim-[0-9a-f]{8})\b");
pattern!(TRACE, r"\btrace-\d{8}T\d{6}Z-[\w.-]+");
pattern!(HEX, r"\b[0-9a-fA-F]{12,64}\b");
pattern!(TOKEN, r"[\w./-]+");
pattern!(
    EXT,
    r"(?i)\.(?:md|py|rs|json|jsonl|toml|yaml|yml|txt|sh|sql|js|ts|tsx|jsx|swift|html|css|csv)$"
);
pattern!(TOP, r"^(?:wiki|docs|scripts|tests|rust|eval)/");
pattern!(QUOTED, r#""([^"]{1,500})"|`([^`]{1,500})`"#);
pattern!(ERR_WORD, r"\b[A-Z]\w*(?:Error|Exception)\b");
pattern!(ERR_CAPS, r"\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b");
pattern!(ERR_OTHER, r"(?i)\bTraceback\b|\berror:|\bexit code \d+");
pattern!(FLAG, r"(?:^|[\s\x1C-\x1F])(--[a-z][\w-]*)");
pattern!(METHOD, r"\b\w+(?:\.\w+){1,8}\(");
pattern!(NAMESPACE, r"\b\w+::\w+");
pattern!(SNAKE, r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b");
pattern!(CAMEL, r"\b[a-z]+[A-Z][A-Za-z0-9]*\b");
pattern!(PASCAL, r"\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b");
pattern!(SLUG, r"^[a-z0-9]+(?:-[a-z0-9]+)+$");

fn first<'a>(patterns: &[&Regex], text: &'a str) -> Option<&'a str> {
    patterns
        .iter()
        .filter_map(|re| {
            let m = re.captures(text)?;
            let hit = m.get(1).or_else(|| m.get(0))?;
            Some((hit.start(), hit.as_str()))
        })
        .min()
        .map(|(_, s)| s)
}

fn path_token(q: &str) -> Option<&str> {
    TOKEN.find_iter(q).map(|m| m.as_str()).find_map(|token| {
        let tok = if token.starts_with("./") {
            token.trim_start_matches("./").trim_end_matches('.')
        } else {
            token.trim_matches('.')
        };
        if !tok.starts_with('.') && EXT.is_match(tok) {
            // Product names like Node.js are common in prose.
            if !tok.contains('/')
                && tok.to_ascii_lowercase().ends_with(".js")
                && tok.starts_with(char::is_uppercase)
            {
                return None;
            }
            return Some(tok);
        }
        let path_shape = tok.matches('/').count() >= 2
            && tok.contains(['.', '_'])
            && !tok
                .split('/')
                .any(|seg| !seg.is_empty() && seg.chars().all(char::is_numeric));
        (TOP.is_match(tok) || path_shape).then_some(tok)
    })
}

fn is_error(s: &str) -> bool {
    ERR_WORD.is_match(s) || ERR_CAPS.is_match(s) || ERR_OTHER.is_match(s)
}

fn unique(items: impl Iterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    items.filter(|s| seen.insert(s.clone())).collect()
}

pub(super) fn route(q: &str, decision_exists: impl FnOnce(&str) -> bool) -> Route<'_> {
    let claims = unique(CLAIM.find_iter(q).map(|m| m.as_str().to_owned()));
    let trace = TRACE.find(q).map(|m| m.as_str());
    let hashes = unique(
        HEX.find_iter(q)
            .map(|m| m.as_str())
            .filter(|s| {
                s.bytes().any(|b| b.is_ascii_digit()) && s.bytes().any(|b| b.is_ascii_alphabetic())
            })
            .map(str::to_ascii_lowercase),
    );
    let path = path_token(q);
    let quoted = QUOTED
        .captures(q)
        .and_then(|m| m.get(1).or_else(|| m.get(2)))
        .map(|m| m.as_str());
    let err = first(&[&ERR_WORD, &ERR_CAPS], q);
    let error_shape = err.is_some() || ERR_OTHER.is_match(q);
    let code = first(&[&FLAG, &METHOD, &NAMESPACE, &SNAKE], q).or_else(|| {
        if q.split(py_isspace).filter(|s| !s.is_empty()).count() <= 5 {
            first(&[&CAMEL, &PASCAL], q)
        } else {
            None
        }
    });
    let slug = q.trim_matches(py_isspace);
    let decision = SLUG.is_match(slug) && decision_exists(slug);
    let rules = [
        (!claims.is_empty(), "claim_id"),
        (trace.is_some(), "trace_id"),
        (!hashes.is_empty(), "hash"),
        (path.is_some(), "path"),
        (quoted.is_some(), "quoted"),
        (error_shape, "error_shape"),
        (code.is_some(), "code_shape"),
        (decision, "decision_slug"),
    ]
    .into_iter()
    .filter_map(|(hit, name)| hit.then_some(name))
    .collect();
    let mut r = Route {
        rules,
        ..Default::default()
    };
    (r.class, r.literal) = if !claims.is_empty() {
        r.claim = true;
        r.keys = claims;
        ("exact_identifier", None)
    } else if trace.is_some() {
        ("literal", trace)
    } else if !hashes.is_empty() {
        r.keys = hashes;
        ("hash", None)
    } else if path.is_some() {
        ("path", path)
    } else if let Some(span) = quoted {
        (
            if is_error(span) {
                "error_string"
            } else {
                "literal"
            },
            quoted,
        )
    } else if error_shape && (err.is_some() || code.is_none()) {
        ("error_string", err)
    } else if code.is_some() {
        ("code", code)
    } else if decision {
        r.keys.push(slug.to_owned());
        ("exact_identifier", None)
    } else {
        ("semantic", None)
    };
    r
}

impl Route<'_> {
    pub fn literal(&self) -> Option<&str> {
        self.literal
            .or_else(|| self.keys.first().map(String::as_str))
    }

    pub fn authoritative(&self) -> bool {
        self.class == "exact_identifier"
            || (self.class == "hash" && self.keys.iter().any(|k| k.len() == 64))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classes_and_literals_match_python_rules() {
        for (query, class, literal) in [
            (
                "clm_0123456789abcdef in root.md",
                "exact_identifier",
                "clm_0123456789abcdef",
            ),
            ("claim-0a1b2c3d", "exact_identifier", "claim-0a1b2c3d"),
            (
                "trace-20261213T010203Z-abc",
                "literal",
                "trace-20261213T010203Z-abc",
            ),
            ("AB12CD34EF56", "hash", "ab12cd34ef56"),
            ("././wiki/guide.md.", "path", "wiki/guide.md"),
            ("../docs/guide.md", "path", "/docs/guide.md"),
            ("scripts/foo_bar.py", "path", "scripts/foo_bar.py"),
            ("docs/a/b", "path", "docs/a/b"),
            (
                "lorem \"connection reset by peer\"",
                "literal",
                "connection reset by peer",
            ),
            (
                "\u{60}ValueError: bad thing\u{60}",
                "error_string",
                "ValueError: bad thing",
            ),
            (
                "SUITE_RENEWAL_REQUIRED",
                "error_string",
                "SUITE_RENEWAL_REQUIRED",
            ),
            ("Traceback in eval_planner", "code", "eval_planner"),
            ("search_hybrid failed", "code", "search_hybrid"),
            ("EmbeddingSpaceMismatch", "code", "EmbeddingSpaceMismatch"),
            ("find --require", "code", "--require"),
            ("a.method(", "code", "a.method("),
            ("a::method", "code", "a::method"),
        ] {
            let r = route(query, |_| false);
            assert_eq!((r.class, r.literal()), (class, Some(literal)), "{query}");
        }
    }

    #[test]
    fn precedence_and_noisy_prose() {
        for q in [
            "خانه‌های قدیمی تهران",
            "",
            "what is Node.js",
            "meeting on 12/13/2026",
            "how do I set up GitHub Actions deploy keys",
            "client/server/database design",
            "deadbeef",
            "soft-word",
            "abcdefabcdef",
            "۱۴۰۳/۰۹/۲۲",
            "what failed in Q3",
        ] {
            assert_eq!(route(q, |_| false).class, "semantic", "{q}");
        }
        assert_eq!(route("soft-word", |_| true).class, "exact_identifier");
        let r = route("\"SUITE_RENEWAL_REQUIRED\" in scripts/z1b.py", |_| false);
        assert_eq!(r.rules, ["path", "quoted", "error_shape"]);
        assert_eq!(r.class, "path");
        assert_eq!(route("Traceback in code", |_| false).literal(), None);
        let r = route("AB12CD34EF56 ab12cd34ef56", |_| false);
        assert_eq!(r.keys, ["ab12cd34ef56"]);
    }
}

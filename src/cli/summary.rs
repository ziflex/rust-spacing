//! Counts by rule and skip reason, written to stderr after the findings.

use std::collections::BTreeMap;
use std::io::{self, Write};

use super::Checked;
use crate::{Rule, SkipReason};

/// Counts by rule and skip reason.
#[derive(Debug, Default)]
pub(super) struct Summary {
    files: usize,
    findings: BTreeMap<Rule, usize>,
    affected: BTreeMap<Rule, usize>,
    skipped: BTreeMap<Option<Rule>, usize>,
    reasons: BTreeMap<SkipReason, usize>,
}

impl Summary {
    pub(super) fn new(checked: &[Checked]) -> Summary {
        let mut summary = Summary {
            files: checked.len(),
            ..Summary::default()
        };

        for file in checked {
            for rule in Rule::ALL {
                let count = file
                    .report
                    .findings
                    .iter()
                    .filter(|f| f.rule == rule)
                    .count();
                *summary.findings.entry(rule).or_default() += count;
                *summary.affected.entry(rule).or_default() += usize::from(count > 0);
            }

            for skip in &file.report.skips {
                *summary.skipped.entry(skip.rule).or_default() += 1;
                *summary.reasons.entry(skip.reason).or_default() += 1;
            }
        }

        summary
    }

    fn count(map: &BTreeMap<Rule, usize>, rule: Rule) -> usize {
        map.get(&rule).copied().unwrap_or(0)
    }

    pub(super) fn gaps(&self) -> usize {
        Rule::ALL
            .into_iter()
            .filter(|rule| rule.is_gap())
            .map(|rule| Self::count(&self.findings, rule))
            .sum()
    }

    fn skips(&self) -> usize {
        self.skipped.values().sum()
    }

    pub(super) fn changed(
        &self,
        revision: &str,
        base: &str,
        err: &mut dyn Write,
    ) -> io::Result<()> {
        let short = &base[..base.len().min(12)];

        writeln!(
            err,
            "rust-spacing: {} blocking gap(s) at changed boundaries (S001 {}, S002 {}, S003 {}), \
             {} advisory A001, {} skipped, in {} changed file(s) since merge base {short}",
            self.gaps(),
            Self::count(&self.findings, Rule::S001),
            Self::count(&self.findings, Rule::S002),
            Self::count(&self.findings, Rule::S003),
            Self::count(&self.findings, Rule::A001),
            self.skips(),
            self.files,
        )?;

        if self.gaps() > 0 {
            writeln!(
                err,
                "rust-spacing: review the patch from `fix --base {revision}`, apply it, then rerun"
            )?;
        }

        Ok(())
    }

    pub(super) fn table(&self, err: &mut dyn Write) -> io::Result<()> {
        writeln!(err, "rust-spacing: advisory scan of {} file(s)", self.files)?;
        writeln!(err, "rule  findings  files  fixable  skipped")?;

        for rule in Rule::ALL {
            let findings = Self::count(&self.findings, rule);
            let fixable = if rule.is_gap() { findings } else { 0 };
            let skipped = self.skipped.get(&Some(rule)).copied().unwrap_or(0);

            writeln!(
                err,
                "{rule}  {findings:>8}  {:>5}  {fixable:>7}  {skipped:>7}",
                Self::count(&self.affected, rule)
            )?;
        }

        let regions = self.skipped.get(&None).copied().unwrap_or(0);
        writeln!(err, "rustfmt::skip regions left as written: {regions}")?;

        for (reason, count) in &self.reasons {
            writeln!(err, "skipped, {reason}: {count}")?;
        }

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::check;

    fn summary(text: &str) -> Summary {
        Summary::new(&[Checked {
            path: "case.rs".into(),
            text: text.into(),
            report: check(text).unwrap(),
        }])
    }

    #[test]
    fn every_gap_rule_blocks_and_the_advisory_does_not() {
        for (text, rule) in [
            ("fn a() {}\nfn b() {}\n", Rule::S001),
            ("fn a() {\n    b();\n    if c {}\n    d();\n}\n", Rule::S002),
            (
                "fn a() {\n    b();\n    let c = || {\n        1\n    };\n}\n",
                Rule::S003,
            ),
        ] {
            let summary = summary(text);
            let count = Summary::count(&summary.findings, rule);
            assert!(count > 0, "{rule}");
            assert_eq!(summary.gaps(), count, "{rule}");
        }

        let advisory = summary("struct A;\n\nfn b() {}\n\nimpl A {}\n");
        assert_eq!(Summary::count(&advisory.findings, Rule::A001), 1);
        assert_eq!(advisory.gaps(), 0);
    }
}

//! S003: a blank line around a local `let` whose direct initializer is a
//! multiline `if`, `match`, `loop`, `async` block or block-bodied closure.

mod common;

use common::{clean, code, diff, findings, fixed, lines, skips};
use rust_spacing::check;

/// Reduced from a report renderer that rustfmt accepts without any gap.
const REPORT: &str = r#"
fn report(worker: Option<&str>) -> String {
    let label = if worker.is_some() {
        "Worker claim"
    } else {
        "Submitted claim:"
    };
    let render = |claim: &str| {
        let claim = claim.trim();
        format!("{label} {claim}")
    };
    // Preserve the original rendering.
    render("ready")
}
"#;

/// S003 findings on `at`, as `lines` lists them.
fn s003(at: &[usize]) -> Vec<(usize, String)> {
    at.iter().map(|&line| (line, "S003".into())).collect()
}

/// `let` between two simple statements in a function body.
fn between(binding: &str) -> String {
    format!("fn f() {{\n    before();\n{binding}\n    after();\n}}\n")
}

#[test]
fn a_report_renderer_separates_its_label_closure_and_use() {
    let text = code(REPORT);

    assert_eq!(
        findings(text),
        code(
            r#"
7: S003 blank line needed above: separate the multiline closure binding on line 7 from the multiline `if` binding ending on line 6
11: S003 blank line needed above: separate the tail expression on line 12 from the multiline closure binding ending on line 10
"#
        )
    );

    assert_eq!(
        diff(text),
        code(
            r#"
diff --git a/case.rs b/case.rs
--- a/case.rs
+++ b/case.rs
@@ -6,2 +6,3 @@
     };
+
     let render = |claim: &str| {
@@ -10,2 +11,3 @@
     };
+
     // Preserve the original rendering.
"#
        )
    );

    assert_eq!(diff(&fixed(text)), "");
}

#[test]
fn a_binding_without_a_later_sibling_needs_no_gap_below() {
    let text = code(REPORT).replace(
        "    // Preserve the original rendering.\n    render(\"ready\")\n",
        "",
    );

    assert_eq!(lines(&text), s003(&[7]));
}

#[test]
fn every_qualifying_initializer_needs_gaps_on_both_sides() {
    for initializer in [
        "if a {\n        1\n    } else {\n        2\n    }",
        "if let Some(b) = a {\n        b\n    } else if c {\n        1\n    } else {\n        2\n    }",
        "match a {\n        _ => 1,\n    }",
        "loop {\n        break 1;\n    }",
        "'outer: loop {\n        break 'outer 1;\n    }",
        "async {\n        1\n    }",
        "async move {\n        1\n    }",
        "|| {\n        1\n    }",
        "move |a: u8| -> u8 {\n        a\n    }",
        "async move |a| {\n        a\n    }",
    ] {
        let text = between(&format!("    let x = {initializer};"));
        let after = text.lines().count() - 1;
        assert_eq!(lines(&text), s003(&[3, after]), "{text}");
        fixed(&text);
    }
}

#[test]
fn messages_name_each_kind_of_binding() {
    let text = code(
        r#"
fn kinds(a: bool) {
    let b = match a {
        _ => 1,
    };
    let c = loop {
        break b;
    };
    let d = async {
        c
    };
    drop(d);
}
"#,
    );

    assert_eq!(
        findings(text),
        code(
            r#"
5: S003 blank line needed above: separate the multiline `loop` binding on line 5 from the multiline `match` binding ending on line 4
8: S003 blank line needed above: separate the multiline `async` block binding on line 8 from the multiline `loop` binding ending on line 7
11: S003 blank line needed above: separate the statement on line 11 from the multiline `async` block binding ending on line 10
"#
        )
    );
}

#[test]
fn typed_mutable_and_destructured_bindings_qualify() {
    for pattern in [
        "x: u8",
        "mut x",
        "(x, y)",
        "Point { x, y }",
        "Point {\n        x,\n        y,\n    }: Point",
    ] {
        let text = between(&format!(
            "    let {pattern} = match a {{\n        _ => b,\n    }};"
        ));
        let after = text.lines().count() - 1;
        assert_eq!(lines(&text), s003(&[3, after]), "{text}");
    }
}

#[test]
fn other_multiline_initializers_stay_compact() {
    for binding in [
        "let x = {\n        1\n    };",
        "let x = unsafe {\n        g()\n    };",
        "let x = 'a: {\n        break 'a 1;\n    };",
        "let Some(x) = a else {\n        return;\n    };",
        "x = match a {\n        _ => 1,\n    };",
        "let x = |a| match a {\n        _ => 1,\n    };",
        "let x = || async move {\n        1\n    };",
        "let x = call(|| {\n        1\n    });",
        "let x = items\n        .iter()\n        .map(|a| {\n            a\n        });",
        "let x = Point {\n        x: 1,\n    };",
        "let x = vec![\n        1,\n    ];",
        "let x = (match a {\n        _ => 1,\n    });",
        "let x = async {\n        1\n    }\n    .await;",
        "let x = match a {\n        _ => b,\n    }?;",
        "let x = if a {\n        1\n    } else {\n        2\n    }\n    .max(3);",
        "let x = &match a {\n        _ => 1,\n    };",
        "let x = match a {\n        _ => 1,\n    } as u8;",
        "let x;",
    ] {
        clean(&between(&format!("    {binding}")));
    }
}

#[test]
fn a_single_line_initializer_never_qualifies() {
    for binding in [
        "let x = if a { 1 } else { 2 };",
        "let x = |a| { a };",
        "let (\n        x,\n        y,\n    ) = if a { b } else { c };",
        "let x: Result<\n        u8,\n        u8,\n    > = match a { _ => b };",
        "let x =\n        if a { 1 } else { 2 };",
        "let x = // why\n        if a { 1 } else { 2 };",
        "let x = /* why\n    */ if a { 1 } else { 2 };",
        "let x = #[allow(\n        unused\n    )]\n    match a { _ => 1 };",
        "#[allow(\n        unused\n    )]\n    let x = if a { 1 } else { 2 };",
    ] {
        clean(&between(&format!("    {binding}")));
    }

    clean("fn f() {\n    let a = 1;\n    let b = 2;\n    drop((a, b));\n}\n");
}

#[test]
fn s002_keeps_its_boundary_and_message_in_both_orders() {
    let text = code(
        r#"
fn mixed(a: bool) {
    let b = if a {
        1
    } else {
        2
    };
    if b > 1 {
        return;
    }
    let c = match b {
        _ => 3,
    };
    drop(c);
}
"#,
    );

    assert_eq!(
        findings(text),
        code(
            r#"
7: S002 blank line needed above: separate the standalone `if` on line 7 from the statement ending on line 6
10: S002 blank line needed above: separate the statement on line 10 from the standalone `if` ending on line 9
13: S003 blank line needed above: separate the statement on line 13 from the multiline `match` binding ending on line 12
"#
        )
    );

    fixed(text);
}

#[test]
fn block_edges_and_existing_blank_lines_are_left_alone() {
    clean(code(
        r#"
fn only() {
    let run = || {
        1
    };
}

fn spaced(a: bool) -> u8 {
    let b = if a {
        1
    } else {
        2
    };


    let c = match b {
        _ => 3,
    };

    // The result.
    c
}
"#,
    ));
}

#[test]
fn comments_and_attributes_stay_attached() {
    let text = code(
        r#"
fn attached(a: u8) -> u8 {
    before();
    // Why this value.
    #[allow(unused)]
    let b = match a {
        _ => 1,
    }; // done
    /// Documented.
    fn inner() {}
    inner();
    b
}
"#,
    );

    assert_eq!(lines(text), s003(&[3, 8]));

    assert_eq!(
        fixed(text),
        text.replace("before();\n", "before();\n\n")
            .replace("// done\n", "// done\n\n")
    );
}

#[test]
fn unclear_comments_and_same_line_layouts_are_skipped() {
    let text = code(
        r#"
fn unclear(a: u8) {
    let b = match a {
        _ => 1,
    };
    /* block */
    drop(b);

    let c = match a {
        _ => 1,
    };
        // indented differently
    drop(c);

    let d = match a {
        _ => 1,
    }; drop(d);
}
"#,
    );

    assert_eq!(findings(text), "");

    assert_eq!(
        skips(text),
        [
            "6 S003 ambiguous comment attachment",
            "12 S003 ambiguous comment attachment",
            "16 S003 same-line layout",
        ]
    );
}

#[test]
fn rustfmt_skip_keeps_the_inside_and_not_the_boundary() {
    let skipped = code(
        r#"
#[rustfmt::skip]
fn table(a: u8) {
    let b = match a {
        _ => 1,
    };
    drop(b);
}
"#,
    );

    assert_eq!(findings(skipped), "");
    assert_eq!(skips(skipped), ["2 - rustfmt::skip region"]);

    // Like S002, the gap outside a skipped statement is still checked.
    let statement = code(
        r#"
fn partly(a: u8) {
    #[rustfmt::skip]
    let run = || {
        let b = match a {
            _ => 1,
        };
        b
    };
    run();
}
"#,
    );

    assert_eq!(lines(statement), s003(&[9]));
    assert_eq!(skips(statement), ["3 - rustfmt::skip region"]);
    fixed(statement);
}

#[test]
fn nested_bindings_are_checked_inside_any_initializer() {
    let text = code(
        r#"
fn nested(a: u8) -> u8 {
    let b = {
        let c = match a {
            _ => 1,
        };
        c
    };
    let d = (|| {
        let e = if a > 1 {
            1
        } else {
            2
        };
        e
    })();
    b + d
}
"#,
    );

    assert_eq!(lines(text), s003(&[6, 14]));
    fixed(text);
}

#[test]
fn unicode_crlf_and_a_missing_final_newline_are_preserved() {
    let lf =
        "fn ü() -> u8 {\n    let ß = match \"日本 😀\" {\n        _ => 1, // ✓\n    };\n    ß\n}";
    let gapped = lf.replace("};\n", "};\n\n");

    assert_eq!(lines(lf), s003(&[5]));
    assert_eq!(fixed(lf), gapped);

    let crlf = lf.replace('\n', "\r\n");
    assert_eq!(lines(&crlf), s003(&[5]));
    assert_eq!(fixed(&crlf), gapped.replace('\n', "\r\n"));
}

#[test]
fn each_missing_gap_is_fixed_once() {
    let text = code(REPORT);
    let partly = rust_spacing::patch::fix(text, &[7]).unwrap();
    assert_eq!(lines(&partly), s003(&[12]));
    assert_eq!(check(&fixed(text)).unwrap().gaps(), Vec::<usize>::new());
}

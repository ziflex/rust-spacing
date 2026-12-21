# rust-spacing

Check blank lines in the Rust code you change. Run it alongside `rustfmt` to
separate definitions and make branches, loops and early returns easier to
spot. A pull request can enforce these rules at the lines you touch while
leaving existing gaps elsewhere for another day.

## Quick start

Install Rust and Git first. The CLI runs Git in your working tree. This
repository pins Rust 1.100.1. After publication, install the CLI from
crates.io or pin the first release.

```sh
cargo install rust-spacing --locked
cargo install rust-spacing --version 0.1.0 --locked
```

To build from a checkout, run

```sh
cargo install --locked --path .
```

From the Git worktree you want to check, choose a base revision available
locally. Replace `origin/main` if your project uses another branch.

```sh
rust-spacing check --base origin/main
rust-spacing fix --base origin/main > spacing.patch
```

`fix` writes a unified diff to stdout and a summary to stderr. It leaves your
working tree untouched. Review the patch. If it contains changes, apply it
from the repository root and rerun the check.

```sh
git apply --check spacing.patch && git apply spacing.patch
rust-spacing check --base origin/main
```

## Rules

| Rule | What it reports | Fixable? |
| --- | --- | --- |
| S001 | Missing blank line between sibling definitions, including methods with bodies, types and implementations | Yes |
| S002 | Missing blank line before or after a standalone `if`, `match`, `for`, `while` or `loop` with a neighbour | Yes |
| S003 | Missing blank line before or after a local `let` whose initializer is a multiline `if`, `match`, `loop`, `async` block or closure with a block body | Yes |
| A001 | Unrelated items between a local type and its implementations | Advisory only |

S003 looks at the outer initializer only. Single-line initializers, plain
blocks, `let … else`, calls, chains, struct literals, macros and closures
without a block body can stay compact, as can a qualifying expression inside
parentheses or followed by `.await` or `?`. Two such bindings share one blank
line. Where S002 already covers a boundary, S003 adds nothing.

Control flow used as a value anywhere else, such as an argument, a match arm
or a tail expression, stays with its surrounding expression. Imports, fields,
variants, trait signatures and match arms can stay compact. The checker
leaves macro bodies and literals alone. Use `--show-skips` with `check` to
see ambiguous comments, same-line layouts and regions marked with
`#[rustfmt::skip]`.

### Before

This example produces two S001 findings, two S002 findings and one A001
advisory. The patch inserts four blank lines.

```rust
struct Report(Vec<String>);
fn render(report: &Report) -> String {
    let rows = report.rows();
    if rows.is_empty() {
        return "No runs".into();
    }
    rows.join("\n")
}
impl Report {
    fn rows(&self) -> &[String] {
        &self.0
    }
}
```

### After

Here the author also moved `impl Report` next to its type to address A001.
The tool only inserts blank lines. It never moves code.

```rust
struct Report(Vec<String>);

impl Report {
    fn rows(&self) -> &[String] {
        &self.0
    }
}

fn render(report: &Report) -> String {
    let rows = report.rows();

    if rows.is_empty() {
        return "No runs".into();
    }

    rows.join("\n")
}
```

## What gets checked

- `check --base <REV>` compares the merge base of `REV` and `HEAD` with your
  working tree, including staged and unstaged edits. A boundary includes the
  gap, the two adjacent edge lines and attached comments or attributes.
  Deleting a blank line counts. A pure rename preserves inherited gaps.
- `check --all --show-skips` scans every tracked Rust file and reports all
  findings as advisory. `fix --all` prints a patch for the entire tree.
- Git must know about each file. Use `git add -N path/to/new.rs` to include
  a new file before staging its contents. CI needs enough history to find
  the merge base. A checkout of just the tip may be insufficient.

`check` writes diagnostics to stdout and the summary to stderr. Exit status
**0** means no blocking findings, **1** means changed boundaries have missing
blank lines, and **2** means the command failed, for example because the base
is missing or a file could not be parsed.

## Library

After publication, add `rust-spacing = "0.1.0"` to your dependencies. The
library checks Rust source directly. It needs no Git repository and reports
the one-based line numbers that need a blank line above them.

```rust
let report = rust_spacing::check("fn a() {}\nfn b() {}\n").unwrap();
assert_eq!(report.gaps(), vec![2]);
```

## Development

```sh
cargo fmt --all --check
cargo clippy --locked --all-targets --all-features -- -D warnings
cargo test --locked --all-targets -- --include-ignored
cargo build --locked --release
cargo deny check
```

The opt-in tests exercise the CLI in disposable Git repositories. The
[example tests](tests/guide.rs) check the diagnostics and exact patch for
this README.

The [library](src/lib.rs) parses source text with `syn` and uses byte offsets
from `proc-macro2` spans. [Scope](src/scope.rs) selects changed boundaries
from a diff. [Patch](src/patch.rs) verifies the insertions before emitting a
diff. Only the [Git adapter](src/git.rs) runs Git.

## Origin and license

The checker and its tests came from
[Shallow Thought #12](https://github.com/mess-hq/ShallowThought/pull/12)
at [`e1bb4a6`](https://github.com/mess-hq/ShallowThought/tree/e1bb4a6893ec0264fbcb126d4b1bb691306a3eb4/tools/rust-spacing).

The library and CLI are licensed under the [MIT License](LICENSE).

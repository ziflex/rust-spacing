"""Read-only Cargo checks shared by PRs and releases. Run from the crate root."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def metadata():
    data = json.loads(output("cargo", "metadata", "--format-version", "1", "--locked", "--no-deps"))
    pkg, = data["packages"]
    require(pkg["publish"] == ["crates-io"] and pkg["license"] == "MIT"
            and pkg["readme"] == "README.md" and pkg["description"]
            and pkg["repository"] == "https://github.com/ziflex/rust-spacing"
            and pkg["edition"] == "2024", "unexpected Cargo metadata")
    require({"bin", "lib"} <= {k for t in pkg["targets"] for k in t["kind"]}, "missing target")
    return pkg["name"], pkg["version"], Path(data["target_directory"])


def smoke(root, name, version):
    binary = root / "bin" / name
    repo = root / "fixture"
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args, **kwargs):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, **kwargs)

    def cli(*args, status=0):
        result = subprocess.run([binary, *args], cwd=repo, env=env, capture_output=True)
        require(result.returncode == status, f"expected exit {status}, got {result!r}")
        return result.stdout, result.stderr

    git("init", "-q")
    path = repo / "sample.rs"
    clean = b"fn a() {}\n\nfn b() {}\n"
    path.write_bytes(clean)
    git("add", "sample.rs")
    git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
    require(cli("--version") == (f"{name} {version}\n".encode(), b""), "wrong version output")
    path.write_bytes(clean.replace(b"\n\n", b"\n"))
    base = ("--base", "HEAD")
    out, err = cli("check", *base, status=1)
    require(out.startswith(b"sample.rs:2: S001 ") and b"1 blocking gap" in err, "missing gap")
    patch, err = cli("fix", *base)
    require(patch == (b"diff --git a/sample.rs b/sample.rs\n--- a/sample.rs\n+++ b/sample.rs\n"
                      b"@@ -1,2 +1,3 @@\n fn a() {}\n+\n fn b() {}\n")
            and b"patch inserts 1" in err, "unexpected patch or summary")
    git("apply", "--check", "-", input=patch)
    git("apply", "-", input=patch)
    require(path.read_bytes() == clean and not cli("check", *base)[0], "dirty after fix")
    require(not cli("fix", *base)[0], "second patch not empty")
    out, err = cli("check", "--base", "no-such-base", status=2)
    require(not out and b"error:" in err, "invalid base did not produce an error")
    print(f"{binary} {version}: gap 1, patch applied, clean 0, empty patch, invalid base 2")


def install(name, version, source=None):
    # The archive has no repository toolchain file. Keep the pinned compiler.
    env = dict(os.environ, RUSTUP_TOOLCHAIN=output("rustup", "show", "active-toolchain").split()[0])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "install"
        if source:
            with tarfile.open(source) as archive:
                archive.extractall(tmp, filter="data")
            cwd = Path(tmp) / f"{name}-{version}"
            subprocess.run(["cargo", "test", "--locked", "--all-targets", "--", "--include-ignored"],
                           cwd=cwd, env=env, check=True)
            args = ["--path", "."]
        else:
            cwd = Path(tmp)
            args = [name, "--registry", "crates-io", "--version", version]
        subprocess.run(["cargo", "install", "--locked", "--root", root, *args],
                       cwd=cwd, env=env, check=True)
        smoke(root, name, version)
        if source:
            # Compile the literal README example against the unpacked library.
            example = (cwd / "README.md").read_text().split("## Library\n", 1)[1]
            snippet = example.split("```rust\n", 1)[1].split("```", 1)[0]
            consumer = Path(tmp) / "consumer"
            (consumer / "src").mkdir(parents=True)
            (consumer / "src/main.rs").write_text("fn main() {\n" + snippet + "\n}\n")
            (consumer / "Cargo.toml").write_text(
                '[package]\nname = "consumer"\nversion = "0.0.0"\nedition = "2024"\n'
                f'[dependencies]\n{name} = {{ path = "../{cwd.name}" }}\n'
            )
            (consumer / "Cargo.lock").write_bytes((cwd / "Cargo.lock").read_bytes())
            subprocess.run(["cargo", "run", "--offline"], cwd=consumer, env=env, check=True)


def package(test=True):
    name, version, target = metadata()
    require(not output("git", "status", "--porcelain"), "package from a clean commit")
    if test:
        files = output("cargo", "package", "--locked", "--list").splitlines()
        print("\n".join(files), flush=True)
        expected = set(output("git", "ls-files", "src", "tests").splitlines())
        expected.update(["Cargo.toml", "Cargo.toml.orig", ".cargo_vcs_info.json", "Cargo.lock",
                         "README.md", "LICENSE"])
        require(set(files) == expected, f"unexpected package inventory: {set(files) ^ expected}")
        subprocess.run(["cargo", "publish", "--dry-run", "--locked", "--registry", "crates-io"],
                       check=True)
    subprocess.run(["cargo", "package", "--locked"], check=True)
    archive = target / "package" / f"{name}-{version}.crate"
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    print(f"{archive.name}: {archive.stat().st_size} bytes, sha256={checksum}", flush=True)
    if test:
        install(name, version, archive)
    return checksum


if __name__ == "__main__":
    package()

"""The only step given a crates.io credential. Invoke Cargo exactly once."""

import os
import re
import subprocess
from pathlib import Path


def upload():
    # Cargo can acknowledge an upload before the index changes. Never infer
    # rejection from the exit code or from the absence of an index entry.
    env = dict(os.environ, CARGO_NET_RETRY="0", CARGO_TERM_COLOR="never")
    result = subprocess.run(["cargo", "publish", "--locked", "--registry", "crates-io"],
                            env=env, capture_output=True, text=True)
    # Do not forward arbitrary registry messages or authentication diagnostics.
    if result.returncode == 0 or re.search(r"(?m)^\s*Uploaded\s", result.stderr):
        return "acknowledged"
    if re.search(r"(?m)^\s*the remote server responded with an error "
                 r"\(status (400|401|403|413|422) [^)]+\):", result.stderr):
        return "rejected"
    return "uncertain"


if __name__ == "__main__":
    if (os.getenv("GITHUB_RUN_ATTEMPT") != "1" or not os.getenv("CARGO_REGISTRY_TOKEN")
            or not os.getenv("DEPLOYMENT", "").isdecimal()
            or os.getenv("OPERATION") not in ("publish", "retry-publish")):
        raise SystemExit("Only a new, authorized dispatch may upload")
    result = upload()
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        print(f"outcome={result}", file=stream)

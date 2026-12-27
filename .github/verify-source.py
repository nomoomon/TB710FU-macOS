"""Complete a TB710FU board checkout from its fixed public source revision."""
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import tarfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / ".github/board-inputs.json").read_bytes())
URL = "https://codeload.github.com/limingerf/UniXNU-tb710fu/tar.gz/" + SPEC["upstream_revision"]


def target(name):
    path = ROOT / name
    if path.is_symlink() or ROOT not in path.resolve().parents:
        raise SystemExit("Unexpected board path " + name)
    return path


def upstream():
    for attempt in range(3):
        try:
            with urlopen(URL, timeout=120) as response:
                return response.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(3 * (1 + attempt))


def restore():
    missing = {n for n in SPEC["upstream"] if not target(n).exists()}
    if not missing:
        return
    with tarfile.open(fileobj=io.BytesIO(upstream()), mode="r:gz") as archive:
        for member in archive:
            name = member.name.partition("/")[2]
            if name not in missing or not member.isfile():
                continue
            data = archive.extractfile(member).read()
            if sha256(data).hexdigest() != SPEC["upstream"][name]:
                raise SystemExit("Upstream mismatch for " + name)
            path = target(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(data)
            if name in SPEC["executable"]:
                path.chmod(0o755)
            missing.remove(name)
    if missing:
        raise SystemExit("Missing upstream inputs " + repr(sorted(missing)))


def main():
    restore()
    for name, diff in SPEC["deltas"].items():
        digest = sha256(target(name).read_bytes()).hexdigest()
        if digest == SPEC["files"][name]:
            continue
        if digest != SPEC["upstream"][name]:
            raise SystemExit("Unexpected base for " + name)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn",
                        str(target(diff))], cwd=ROOT, check=True)
    for name, digest in SPEC["files"].items():
        path = target(name)
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            raise SystemExit("Board input mismatch for " + name)
    print("Verified", len(SPEC["files"]), "board inputs.")
    print("Input archive SHA-256:", SPEC["source_sha256"])


if __name__ == "__main__":
    main()

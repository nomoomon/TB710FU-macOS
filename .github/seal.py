"""Create an encrypted CMS envelope for the selected workflow output."""
import base64
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

OUTPUTS = {
    "kernel": (".work/artifacts", None),
    "gpu": ("build/tb710fu-native-metal-v2", [
        "gpuaddon.bin", "NativeAdrenoMetal.bundle.tar.gz", "report.json",
    ]),
    "touch": ("out/touch", [
        "OPDTouchControl.tar.gz", "signed.txt", "TB710FUTestScreenshot.tar.gz",
        "capture-signed.txt",
    ]),
}


def openssl():
    if sys.platform == "darwin":
        prefix = subprocess.check_output(["brew", "--prefix", "openssl@3"], text=True)
        return str(Path(prefix.strip()) / "bin/openssl")
    return "openssl"


def main(kind):
    root, names = OUTPUTS[kind]
    root = Path(root).resolve(strict=True)
    paths = sorted(root.rglob("*")) if names is None else [root / n for n in names]
    temp = Path(os.environ["RUNNER_TEMP"])
    dest = temp / ("tb710fu-" + kind + ".cms")
    with TemporaryDirectory(dir=temp) as tmp:
        cert = Path(tmp) / "recipient.der"
        cert.write_bytes(base64.b64decode(os.environ["RECIPIENT_DER"], validate=True))
        pem = Path(tmp) / "recipient.pem"
        binary = openssl()
        subprocess.run([binary, "x509", "-inform", "DER", "-in", str(cert),
                        "-out", str(pem)], check=True)
        bundle = Path(tmp) / "artifact.zip"
        with ZipFile(bundle, "x", ZIP_DEFLATED, compresslevel=5) as archive:
            for path in paths:
                rel = path.relative_to(root)
                if names is None and (path.is_dir() or any(p.startswith(".") for p in rel.parts)):
                    continue
                if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:
                    raise SystemExit("Unexpected artifact path " + rel.as_posix())
                archive.write(path, rel.as_posix())
            if not archive.namelist():
                raise SystemExit("No output for " + kind)
        subprocess.run([
            binary, "cms", "-encrypt", "-binary", "-aes-256-gcm",
            "-in", str(bundle), "-outform", "DER", "-out", str(dest),
            "-recip", str(pem), "-keyopt", "rsa_padding_mode:oaep",
            "-keyopt", "rsa_oaep_md:sha256",
        ], check=True)
    print("Encrypted", kind, "output:", dest.stat().st_size, "bytes")


if __name__ == "__main__":
    main(sys.argv[1])

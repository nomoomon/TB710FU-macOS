# TB710FU · UniXNU for macOS

Experimental board support for the Lenovo TB710FU (Snapdragon 8 Gen 3, Adreno 750). This source tree contains the board configuration, drivers, patches, host tests and build recipes for the macOS 27 target. See [STATUS.md](STATUS.md) for the scope of the current hardware testing.

## Build inputs

The board uses [UniXNU](https://github.com/UniXNU/UniXNU) and the [TB710FU port](https://github.com/limingerf/UniXNU-tb710fu/tree/4c507c15b5932aa0f6319bbe3704688d684a1dbd). Framework and driver pins are recorded in `upstream.lock.json`, `feeds.toml` and `unixnu.lock`. The public tree contains only local changes and build support. Local test fixtures that refer to prior packages are excluded. Additional device work draws on the OnePlus, OPPO and Xiaomi ports. Original notices are retained in the corresponding files, including [OnePlusKeyStore](package/LICENSE.OnePlusKeyStore), [QcomUcsi](https://github.com/limingerf/UniXNU-tb710fu/blob/4c507c15b5932aa0f6319bbe3704688d684a1dbd/package/Tb710fuPower/LICENSE.QcomUcsi), [UniXNU](patches/xnu/platform/UniXNU-LICENSE) and [Apple Public Source License](LICENSES/APSL-2.0.txt).

Run `python3 .github/verify-source.py` on a clean checkout. It fetches the pinned upstream archive, restores the 787 unmodified files (including the sensor pack and policy inputs), applies three source diffs to upstream files, then checks every board file against [.github/board-inputs.json](.github/board-inputs.json). Use the manifest for the checked-in revision before editing sources.

## Manual builds

Both workflows use a standard macOS runner. The kernel workflow with `stage=prelink` builds the kernel fileset and the touch utilities. The GPU workflow builds the NativeMetal bundle. Its `publish` switch controls the device-side GPU bundle marker.

Artifacts are CMS envelopes for a build-specific recipient. Create an RSA certificate with OpenSSL 3 outside the checkout. Keep the private key on the receiving machine. Only the single-line base64 DER **public certificate** goes into the `recipient` workflow input. The input and workflow logs are public.

```sh
umask 077
openssl req -x509 -newkey rsa:3072 -nodes -days 7 -subj /CN=TB710FU-build -keyout local.key -out recipient.pem
openssl x509 -in recipient.pem -outform DER | openssl base64 -A
```

After downloading and extracting a workflow artifact, open its envelope locally. Replace the filename with the one for the desired component.

```sh
openssl cms -decrypt -binary -inform DER -in tb710fu-kernel.cms -recip recipient.pem -inkey local.key -out kernel.zip
```

This source distribution excludes OS images, user volumes, device backups, and signing keys. The build outputs are intermediate components. Installation requires separate device-specific packaging and verification.

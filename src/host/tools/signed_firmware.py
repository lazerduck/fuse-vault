#!/usr/bin/env python3
"""Prepare or check a fixed-release RP2354 recovery image. File operations only."""

import argparse
import hashlib
from pathlib import Path
import re
import struct
import subprocess
import tempfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from test_usb_profile import check_profile

FLASH = 0x10000000
JOURNAL = 0x101FE000
UF2_START = (0x0A324655, 0x9E5D5157)
UF2_END = 0x0AB16F30
ARM_S = 0xE48BFF59
# picotool 2.3 --abs-block uses a separate, fixed RP2350-E10 dummy block.
# No other address outside the program area is accepted.
E10 = (struct.pack("<8I", *UF2_START, 0xA000, 0x10FFFF00, 256, 0, 2, 0xE48BFF57)
       + b"\xef" * 256 + bytes.fromhex("04e35799") + bytes(216) + struct.pack("<I", UF2_END))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def check_blocks(data):
    require(len(data) % 512 == 0 and data[:512] == E10, "invalid UF2 or E10 block")
    count = len(data) // 512 - 1
    require(0 < count <= (JOURNAL - FLASH) // 256, "image exceeds program flash")
    for index in range(count):
        block = (index + 1) * 512
        header = struct.unpack_from("<8I", data, block)
        require(header == (*UF2_START, 0x2000, FLASH + index * 256, 256, index, count, ARM_S),
                f"unexpected family, number, flags or address at UF2 block {index}")
        require(data[block+288:block+508] == bytes(220) and
                struct.unpack_from("<I", data, block+508)[0] == UF2_END, "invalid UF2 trailer")


def public_coordinates(public_key):
    key = serialization.load_pem_public_key(public_key.read_bytes())
    require(isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256K1),
            "expected a secp256k1 public key")
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)[1:]


def check_signed(tool, data, public_key, version):
    check_blocks(data)
    trusted = public_coordinates(public_key)
    # Inspect the exact bytes checked above, not a path that could have changed.
    with tempfile.TemporaryDirectory() as tmp:
        uf2 = Path(tmp) / "check.uf2"
        uf2.write_bytes(data)
        report = subprocess.check_output([tool, "info", "-m", uf2], text=True)
    metadata = re.split(r"(?m)^Metadata Block \d+\s*$", report)[1:]
    require(metadata and len(re.findall(r"(?m)^\s*signature:", report)) == 1,
            "expected one signed boot image")
    signed = metadata[-1]
    for field, value in (("block type", "image def"), ("target chip", "RP2350"),
                         ("image type", "ARM Secure"), ("extra security", "enabled"),
                         ("version", version), ("hash", "verified"), ("signature", "verified"),
                         ("public key", trusted.hex().upper())):
        found = re.findall(r"(?m)^[ \t]*" + re.escape(field) + r":[ \t]*(.*)$", signed)
        require(found == [value], f"unexpected or unverified {field}")
    return hashlib.sha256(data).hexdigest()


def sign(tool, elf, private_key, public_key, version, output, accounts):
    require(elf.suffix == ".elf" and output.suffix == ".uf2", "expected ELF input and UF2 output")
    require(not output.exists(), "output exists; preserve the previous image")
    require(private_key.is_file() and private_key.stat().st_mode & 0o077 == 0,
            "use an owner-only signing key file")
    public_coordinates(public_key)
    major, minor = version.split(".")
    require(all(v.isascii() and v.isdecimal() and 0 <= int(v) <= 65535 and str(int(v)) == v
                for v in (major, minor)) and version != "0.0", "expected a nonzero major.minor version")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "candidate.elf"
        source.write_bytes(elf.read_bytes())
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", source, source.with_suffix(".bin")],
                       check=True)
        check_profile(source, debug_cdc=False, accounts=accounts)
        symbols = subprocess.check_output(["arm-none-eabi-nm", source], text=True)
        require(re.search(r"(?m) T fv_require_secure_boot$", symbols),
                "use a build with FV_REQUIRE_SECURE_BOOT=ON")
        sealed = root / "sealed.elf"
        uf2 = root / "sealed.uf2"
        subprocess.run([tool, "seal", "--quiet", "--sign", "--hash", source, sealed, private_key,
                        "--major", major, "--minor", minor], check=True)
        subprocess.run([tool, "uf2", "convert", sealed, uf2, "--family", "rp2350-arm-s",
                        "--abs-block"], check=True)
        data = uf2.read_bytes()
        digest = check_signed(tool, data, public_key, version)
        with output.open("xb") as out:
            out.write(data)
        return digest


def verify(tool, image, public_key, version, expected):
    data = image.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, "recovery digest mismatch")
    return check_signed(tool, data, public_key, version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--picotool", default="picotool")
    sub = parser.add_subparsers(dest="action", required=True)
    sign_parser = sub.add_parser("sign", help="sign a trusted product or accounts build")
    sign_parser.add_argument("elf", type=Path)
    sign_parser.add_argument("--key", required=True, type=Path)
    sign_parser.add_argument("--accounts", action="store_true")
    verify_parser = sub.add_parser("verify", help="check a recovery copy against the approved digest")
    verify_parser.add_argument("--sha256", required=True)
    for p in (sign_parser, verify_parser):
        p.add_argument("uf2", type=Path)
        p.add_argument("--public-key", required=True, type=Path)
        p.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        if args.action == "sign":
            digest = sign(args.picotool, args.elf, args.key, args.public_key,
                          args.version, args.uf2, args.accounts)
        else:
            digest = verify(args.picotool, args.uf2, args.public_key, args.version, args.sha256)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(f"{digest}  {args.uf2}")


if __name__ == "__main__":
    main()

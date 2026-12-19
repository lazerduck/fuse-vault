"""Exercise the installed picotool offline. Never provision or contact a device."""
import argparse
from pathlib import Path
import sys
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import signed_firmware as fw


def write_key(root, name):
    key = ec.generate_private_key(ec.SECP256K1())
    private, public = root / (name + ".pem"), root / (name + ".pub")
    private.touch(mode=0o600)
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                        serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                       serialization.PublicFormat.SubjectPublicKeyInfo))
    return private, public


class Recovery(unittest.TestCase):
    def test_signing_preconditions(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sk, pk = write_key(root, "test")
            out = root / "rejected.uf2"
            with self.assertRaisesRegex(ValueError, "product ID"):
                fw.sign(args.picotool, args.elf, sk, pk, "1.2", out, not args.accounts)
            if args.unguarded:
                with self.assertRaisesRegex(ValueError, "FV_REQUIRE_SECURE_BOOT"):
                    fw.sign(args.picotool, args.unguarded, sk, pk, "1.2", out, args.accounts)
            for version in ("0.0", "9", "1.2.3", "65536.1", "-1.2", "1.02"):
                with self.assertRaises(ValueError):
                    fw.sign(args.picotool, args.elf, sk, pk, version, out, args.accounts)
            sk.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "owner-only"):
                fw.sign(args.picotool, args.elf, sk, pk, "1.2", out, args.accounts)
            self.assertFalse(out.exists())

    def test_rehearsal(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            sk, pk = write_key(root, "test")
            _, wrong = write_key(root, "other")
            out = root / "recovery.uf2"
            version = "1.2"
            tool = args.picotool
            digest = fw.sign(tool, args.elf, sk, pk, version, out, args.accounts)
            self.assertEqual(fw.verify(tool, out, pk, version, digest), digest)
            with self.assertRaisesRegex(ValueError, "public key"):
                fw.verify(tool, out, wrong, version, digest)
            with self.assertRaisesRegex(ValueError, "version"):
                fw.verify(tool, out, pk, "1.3", digest)
            with self.assertRaisesRegex(ValueError, "digest"):
                fw.verify(tool, out, pk, version, "0"*64)
            with self.assertRaises(ValueError):
                fw.sign(tool, args.elf, sk, pk, version, out, args.accounts)
            with self.assertRaises(ValueError):
                fw.check_signed(tool, args.elf.with_suffix(".uf2").read_bytes(), pk, version)
            data = bytearray(out.read_bytes())
            for changed in (data[:-512], data + data[-512:]):
                with self.assertRaises(ValueError):
                    fw.check_blocks(changed)
            data[1024+12:1024+16] = fw.JOURNAL.to_bytes(4, "little")
            with self.assertRaises(ValueError):
                fw.check_blocks(data)
            damaged = bytearray(out.read_bytes())
            damaged[4096+40] ^= 1
            with self.assertRaises(ValueError):
                fw.check_signed(tool, damaged, pk, version)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("elf", type=Path)
    parser.add_argument("--picotool", default="picotool")
    parser.add_argument("--accounts", action="store_true")
    parser.add_argument("--unguarded", type=Path, help="development ELF with the same USB profile")
    args = parser.parse_args()
    unittest.main(argv=[sys.argv[0]])

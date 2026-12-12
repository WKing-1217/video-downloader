"""Build a signed Windows parser bundle with the developer's local DPAPI-protected key."""
import argparse
import base64
import ctypes
import json
import os
from pathlib import Path
import sys
from ctypes import wintypes

from Cryptodome.PublicKey import ECC
from Cryptodome.Signature import eddsa

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from engine_update import ABI, APP_VERSION, KEYS, MODULES, PRODUCT, payload_bytes, verified


class Blob(ctypes.Structure):
    _fields_ = (("size", wintypes.DWORD), ("data", ctypes.c_void_p))


def protect(value, create):
    source = ctypes.create_string_buffer(value)
    incoming = Blob(len(value), ctypes.addressof(source))
    result = Blob()
    call = ctypes.windll.crypt32.CryptProtectData if create else ctypes.windll.crypt32.CryptUnprotectData
    if not call(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--revision", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    private = Path(os.environ["LOCALAPPDATA"]) / "LocalVideoDownloaderDeveloper" / "engine-key.dat"
    if args.init:
        if KEYS.exists() or private.exists():
            parser.error("Refusing to replace an existing key")
        key = ECC.generate(curve="Ed25519")
        private.parent.mkdir(parents=True, exist_ok=True)
        with private.open("xb") as handle:
            handle.write(protect(key.export_key(format="DER"), True))
        with KEYS.open("x", encoding="utf-8") as handle:
            json.dump({"ed25519": key.public_key().export_key(format="PEM")}, handle)
            handle.write("\n")
        print("Generated public key. Back up the developer key using your Windows profile backup.")
        return
    if not args.revision or not args.output:
        parser.error("Specify --revision NUMBER --output path/engine.vde")
    key = ECC.import_key(protect(private.read_bytes(), False))
    payload = dict(product=PRODUCT, abi=ABI, app=APP_VERSION, revision=args.revision,
                   modules={name: (ROOT / (name+".py")).read_text(encoding="utf-8") for name in MODULES})
    signature = eddsa.new(key, mode="rfc8032").sign(payload_bytes(payload))
    raw = payload_bytes({"payload": payload, "signature": base64.b64encode(signature).decode()})
    verified(raw)
    args.output.write_bytes(raw)
    print("Signed", APP_VERSION, args.revision, len(raw))


if __name__ == "__main__":
    main()

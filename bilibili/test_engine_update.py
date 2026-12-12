"""Use ephemeral keys and an isolated engine store. No real signing key needed."""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from Cryptodome.PublicKey import ECC
from Cryptodome.Signature import eddsa

import engine_update as engine


class EngineTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.key = ECC.generate(curve="Ed25519")
        pub = folder / "test.json"
        pub.write_text(json.dumps({"ed25519": self.key.public_key().export_key(format="PEM")}))
        for obj in [patch.object(engine, "KEYS", pub), patch.object(engine, "data_dir", return_value=folder)]:
            obj.start()
            self.addCleanup(obj.stop)

    def sign(self, revision=1, **fields):
        payload = dict(abi=engine.ABI, revision=revision, product=engine.PRODUCT, app=engine.APP_VERSION,
                       modules={key: "def download(): pass" for key in engine.MODULES})
        payload.update(fields)
        signature = eddsa.new(self.key, "rfc8032").sign(engine.payload_bytes(payload))
        return engine.payload_bytes(dict(signature=base64.b64encode(signature).decode(), payload=payload))

    def test_invalid_input(self):
        for data in [b"{}", b"invalid", self.sign().replace(b"pass", b"pass#"), self.sign(0),
                     self.sign(abi="unknown"), self.sign(modules={"arbitrary": "pass"}), self.sign(app="0")]:
            with self.assertRaises(ValueError):
                engine.verified(data)
        self.assertFalse(engine.active_bundle())

    @patch("engine_update.subprocess.run")
    def test_install_probe_failure_downgrade_and_rollback(self, probe):
        probe.return_value.returncode = 0
        probe.return_value.stdout = b"READY 1\n"
        self.assertEqual(engine.install(self.sign(1)), 1)
        with self.assertRaises(ValueError):
            engine.install(self.sign(2))
        self.assertEqual(engine.active_bundle()["revision"], 1)
        probe.return_value.stdout = b"READY 2\n"
        engine.install(self.sign(2))
        with self.assertRaises(ValueError):
            engine.install(self.sign(1))
        engine.rollback()
        self.assertEqual(engine.active_bundle()["revision"], 1)
        engine.rollback()
        self.assertIsNone(engine.active_bundle())

    def test_corrupt_active_falls_back(self):
        folder = engine.engine_dir()
        folder.mkdir(parents=True)
        (folder / "current.vde").write_bytes(b"damaged")
        (folder / "previous.vde").write_bytes(self.sign(3))
        self.assertEqual(engine.active_bundle()["revision"], 3)
        (folder / "previous.vde").write_bytes(b"damaged")
        self.assertIsNone(engine.active_bundle())

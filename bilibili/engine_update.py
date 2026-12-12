"""Signed, ABI-pinned parser bundles. Never load Python from an unverified directory."""
import base64
import hashlib
import importlib.abc
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from Cryptodome.PublicKey import ECC
from Cryptodome.Signature import eddsa

from app_version import APP_VERSION, REPOSITORY
from runtime_paths import data_dir, worker_command
from network_settings import windows_system_proxy

MODULES = ("douyin_adapter", "douyin_gallery", "bilibili_adapter", "download_options", "subtitle_export", "platform_adapters", "downloader")
KEYS = Path(__file__).resolve().parent / "packaging" / "engine-keys.json"
LIMIT = 2 * 1024 * 1024
ABI = "desktop-2.6-v1"
PRODUCT = "LocalVideoDownloader.Engine"
FEED = f"https://github.com/{REPOSITORY}/releases/download/engine-2.6/engine.vde"


def payload_bytes(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def verified(raw, public=None):
    if not raw or len(raw) > LIMIT:
        raise ValueError("内核包大小异常。")
    if public is None:
        public = json.loads(KEYS.read_text(encoding="utf-8"))["ed25519"]
    try:
        envelope = json.loads(raw)
        payload = envelope["payload"]
        signature = base64.b64decode(envelope["signature"], validate=True)
        verifier = eddsa.new(ECC.import_key(public), mode="rfc8032")
        verifier.verify(payload_bytes(payload), signature)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        raise ValueError("内核签名不正确，未安装。") from None
    if (not isinstance(payload, dict) or not isinstance(payload.get("modules"), dict) or
            payload.get("product") != PRODUCT or payload.get("abi") != ABI or
            payload.get("app") != APP_VERSION or type(payload.get("revision")) is not int or
            not 0 < payload["revision"] < 10**9 or set(payload.get("modules", {})) != set(MODULES)):
        raise ValueError("内核版本与当前程序不兼容。")
    for name, code in payload["modules"].items():
        if not isinstance(code, str):
            raise ValueError("内核文件不完整。")
        compile(code, f"<verified/{name}.py>", "exec", dont_inherit=True)
    return payload


class ParserLoader(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, bundle):
        self.modules = bundle["modules"]

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.modules:
            return importlib.util.spec_from_loader(fullname, self, origin=f"<verified/{fullname}.py>")
        return None

    def create_module(self, spec):
        return None

    def get_code(self, fullname):
        return compile(self.modules[fullname], f"<verified/{fullname}.py>", "exec", dont_inherit=True)

    def exec_module(self, module):
        module.__file__ = f"<verified/{module.__name__}.py>"
        exec(self.get_code(module.__name__), module.__dict__)


def engine_dir():
    return data_dir() / "engines" / APP_VERSION


def read_file(path):
    with Path(path).open("rb") as src:
        return src.read(LIMIT + 1)


def active_bundle():
    folder = engine_dir()
    for name in ("current.vde", "previous.vde"):
        try:
            return verified(read_file(folder / name))
        except (OSError, ValueError, SyntaxError):
            continue
    return None


def available(raw):
    candidate = verified(raw)
    if candidate["revision"] <= (active_bundle() or {}).get("revision", 0):
        raise ValueError("当前内核已是该版本或更高版本。")
    return candidate["revision"]


def fetch():
    import requests
    with requests.Session() as s:
        proxy = windows_system_proxy()
        if proxy:
            s.proxies.update(https=proxy)
        with s.get(FEED, timeout=(8, 20), stream=True, headers={"Cache-Control": "no-cache"}) as r:
            if r.status_code == 404:
                raise ValueError("此版本暂未发布独立内核更新。")
            if r.status_code != 200:
                raise ValueError(f"检查内核失败（HTTP {r.status_code}）。")
            raw = bytearray()
            for chunk in r.iter_content(65536):
                raw.extend(chunk)
                if len(raw) > LIMIT:
                    raise ValueError("内核包超出大小限制。")
            return bytes(raw)


def install(raw):
    revision = available(raw)
    folder = engine_dir()
    folder.mkdir(exist_ok=True, parents=True)
    current, previous = folder / "current.vde", folder / "previous.vde"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / "test.vde"
        staged.write_bytes(raw)
        exe, args = worker_command(["--probe-engine", str(staged)])
        check = subprocess.run([exe, *args], capture_output=True, timeout=35,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if check.returncode or check.stdout.strip() != f"READY {revision}".encode():
            raise ValueError("候选内核未通过独立进程检查，原内核保持不变。")
        if hashlib.sha256(read_file(staged)).digest() != hashlib.sha256(raw).digest():
            raise ValueError("内核包在验证后发生变化。")
        if current.is_file():
            old = read_file(current)
            try:
                verified(old)
            except (ValueError, SyntaxError):
                pass
            else:
                backup = Path(tmp) / "backup.vde"
                backup.write_bytes(old)
                backup.replace(previous)
        staged.replace(current)
    return revision


def rollback():
    folder = engine_dir()
    current, previous = folder / "current.vde", folder / "previous.vde"
    if previous.exists():
        try:
            verified(read_file(previous))
        except (ValueError, SyntaxError):
            previous.unlink()
        else:
            previous.replace(current)
            return
    current.unlink(missing_ok=True)

"""Separate process entry point. A parser update never executes inside the desktop GUI."""
import importlib
import runpy
import sys

from engine_update import ParserLoader, active_bundle, read_file, verified


def load(bundle):
    loader = ParserLoader(bundle)
    sys.meta_path.insert(0, loader)
    try:
        module = importlib.import_module("downloader")
        if not callable(module.download):
            raise ImportError("invalid downloader")
    except Exception:
        sys.meta_path.remove(loader)
        for name in loader.modules:
            sys.modules.pop(name, None)
        raise


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--probe-engine":
        bundle = verified(read_file(sys.argv[2]))
        load(bundle)
        print("READY", bundle["revision"])
    else:
        bundle = active_bundle()
        if bundle:
            try:
                load(bundle)
            except Exception:
                print('{"event":"log","message":"Parser failed to initialise, using bundled engine."}', flush=True)
        sys.modules.pop("downloader", None)
        runpy.run_module("downloader", run_name="__main__", alter_sys=True)

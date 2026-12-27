import importlib
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _module_names():
    names = []
    for pkg in ("utils", "loops"):
        for f in sorted((ROOT / pkg).glob("*.py")):
            if f.stem != "__pycache__":
                names.append(f"{pkg}.{f.stem}" if f.stem != "__init__" else pkg)
    for f in sorted(ROOT.glob("commands*.py")):
        names.append(f.stem)
    names.append("config")
    return names


def test_every_module_imports():
    failures = []
    for name in _module_names():
        try:
            importlib.import_module(name)
        except Exception as e:
            failures.append(f"{name}: {type(e).__name__}: {e}")
    assert not failures, "modules failed to import:\n" + "\n".join(failures)

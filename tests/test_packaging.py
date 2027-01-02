import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

# Checked against the module list inside the Decky Loader v4.0.0 binary. Other standard
# library modules may be missing from its frozen Python, so verify before adding one.
FROZEN = {
    "__future__", "asyncio", "base64", "certifi", "codecs", "collections", "dataclasses", "decky", "fcntl", "hashlib", "html",
    "ipaddress", "json", "logging", "math", "os", "pathlib", "re", "secrets", "shutil", "socket", "sqlite3", "ssl", "stat", "struct", "tempfile", "time", "urllib", "zipfile", "autoopt",
    "select", "subprocess", "threading",  # asyncio itself needs these
}


def test_backend_imports_exist_inside_decky():
    for path in [ROOT / "main.py", *(ROOT / "py_modules").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = {node.module}
            else:
                continue
            assert {name.partition(".")[0] for name in names} <= FROZEN, path


def test_manifest_requests_no_root():
    manifest = json.loads((ROOT / "plugin.json").read_text())
    assert manifest["name"] == "AutoOpt AI" and manifest["api_version"] == 1 and manifest["flags"] == []


def test_frontend_calls_match_backend_signatures():
    api = (ROOT / "src/api.ts").read_text()
    calls = {name: args for args, name in re.findall(r"callable<\[(.*?)\],[^(]*\(\"(\w+)\"\)", api)}
    plugin = next(n for n in ast.parse((ROOT / "main.py").read_text()).body if isinstance(n, ast.ClassDef))
    methods = {n.name: len(n.args.args) - 1 for n in plugin.body if isinstance(n, ast.AsyncFunctionDef) and n.name[0] != "_"}
    assert {name: args.count(":") for name, args in calls.items()} == methods


def test_zip_layout(tmp_path, monkeypatch):
    import zipfile

    import package

    for name in ("plugin.json", "package.json", "main.py", "LICENSE", "README.md", "dist/index.js", "bin/autoopt-scan", "py_modules/autoopt/engine.py"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"version": "1.2.3"}')
    (tmp_path / "keys.env").write_text("secret")
    monkeypatch.setattr(package, "ROOT", tmp_path)
    path = package.build()
    names = zipfile.ZipFile(path).namelist()
    assert path.name == "autoopt-ai-v1.2.3.zip"
    assert "autoopt-ai/plugin.json" in names and "autoopt-ai/dist/index.js" in names
    assert "autoopt-ai/bin/autoopt-scan" in names
    assert "autoopt-ai/bin/autoopt-watch" not in names  # runs in 1.26.0 and 1.27.0 while they are updated, so it cannot be overwritten
    assert not any("keys.env" in name for name in names)

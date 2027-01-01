"""Build out/autoopt-ai-v<version>.zip for Decky's "Install Plugin from ZIP"."""
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = "autoopt-ai"  # Decky installs plugins from a single top-level folder


def files() -> list[Path]:
    wanted = [ROOT / name for name in ("plugin.json", "package.json", "main.py", "LICENSE", "README.md")]
    wanted += [ROOT / "dist/index.js", ROOT / "bin/autoopt-watch"]
    wanted += sorted((ROOT / "py_modules/autoopt").glob("*.py"))
    missing = [str(path.relative_to(ROOT)) for path in wanted if not path.is_file()]
    if missing:
        raise SystemExit(f"Missing {', '.join(missing)}. Run: pnpm i && pnpm run build && pnpm run build:rust")
    return wanted


def build() -> Path:
    version = json.loads((ROOT / "package.json").read_text())["version"]
    target = ROOT / "out" / f"{FOLDER}-v{version}.zip"
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files():
            archive.write(path, f"{FOLDER}/{path.relative_to(ROOT).as_posix()}")
    return target


if __name__ == "__main__":
    print(build())

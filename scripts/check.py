import ast
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from rucatalog.domain import Feed, ValidationError
from rucatalog.feeds import read_feed
from rucatalog.settings import Settings


ROOT = Path(__file__).resolve().parents[1]


def main():
    files = [
        path
        for directory in ("rucatalog", "scripts", "tests")
        for path in (ROOT / directory).rglob("*.py")
    ]
    for path in files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    print(f"Синтаксис Python: {len(files)} файлов", flush=True)

    node = shutil.which("node")
    if node:
        scripts = sorted((ROOT / "rucatalog" / "web").glob("*.js"))
        for path in scripts:
            subprocess.run([node, "--check", str(path)], check=True)
        print(f"Синтаксис JS: {len(scripts)} файлов", flush=True)
    else:
        print("Проверка синтаксиса JS пропущена: Node.js не найден", flush=True)

    for path in sorted(ROOT.glob("config.*.json")):
        Settings.read(path)
    examples = ROOT / "examples"
    valid = [*examples.glob("shop-*.json"), *examples.joinpath("pilot").glob("*.json")]
    valid.append(examples / "fixtures" / "corrected-schema.json")
    for path in valid:
        Feed.from_payload(read_feed(path))
    invalid = examples / "fixtures" / "invalid-schema.json"
    try:
        Feed.from_payload(read_feed(invalid))
    except ValidationError as error:
        print(f"Фиды: {len(valid)} корректных, 1 отклонён ({error})", flush=True)
    else:
        raise RuntimeError(f"Фид {invalid.name} с нарушенной схемой принят")

    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    )
    print(json.dumps({"tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors)}))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())

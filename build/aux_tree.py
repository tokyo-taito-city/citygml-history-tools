"""公式配布物の zip から、建物データ以外の付属物（codelists・metadata・schemas・specification）を取り出し、
準備用リポ prep のブランチ aux/<版> に置く（中身は公式のバイト列のまま。ファイルの sha256 の一覧を aux_<版>.json に書く）。

  python3 official/tools/aux_tree.py            # 全6版
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import paths

BASE = Path(__file__).resolve().parent.parent
PREP = BASE / "prep"
DIRS = ("codelists", "metadata", "schemas", "specification")


def main():
    conf = json.loads((BASE / "releases.json").read_text(encoding="utf-8"))
    out = sorted((BASE / "build").glob("run_*"))[-1]
    for r in conf["releases"]:
        z = sorted(paths.OFFICIAL_DATA.glob(f"*/{r['dataset']}.zip"))[0]
        zf = zipfile.ZipFile(z)
        tmp = Path(tempfile.mkdtemp(prefix="aux-"))
        sums = {}
        try:
            for n in zf.namelist():
                if n.endswith("/"):
                    continue
                parts = n.split("/")
                i = next((k for k, p in enumerate(parts[:2]) if p in DIRS), None)
                if i is None:
                    continue
                rel = "/".join(parts[i:])
                data = zf.read(n)
                p = tmp / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                sums[rel] = hashlib.sha256(data).hexdigest()
            idx = PREP / ".git" / f"index-aux-{r['fixed']}"
            idx.unlink(missing_ok=True)
            env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
            run = lambda *a: subprocess.run(["git", "-C", str(PREP), "-c", "core.autocrlf=false", *a], capture_output=True, text=True, check=True, env=env).stdout.strip()
            run(f"--work-tree={tmp}", "add", "-A", "--", ".")
            tree = run("write-tree")
            c = run("commit-tree", tree, "-m", f"付属物：{r['dataset']} の codelists・metadata・schemas・specification（公式のバイト列のまま）")
            run("update-ref", f"refs/heads/aux/{r['fixed']}", c)
            idx.unlink(missing_ok=True)
            (out / f"aux_{r['fixed']}.json").write_text(json.dumps(sums, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            print(r["fixed"], len(sums), "ファイル", tree[:10], flush=True)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    main()

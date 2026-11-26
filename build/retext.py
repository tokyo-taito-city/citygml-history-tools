"""既にある段階（prep の stages/<境界>）に、文面だけを差し替える。建物のデータ（udx）には触れない。

  python3 official/tools/retext.py <古い版> <新しい版>      # build/texts_<古い版>_<新しい版>.json（stages.py texts の出力）を使う

各段階のコミットについて、題名・本文（コミットの本文）と、記録の step.json を新しい文面に置き換えたコミットの列を作り直す。
段階の数・順番・記録のフォルダ名が、文面の側と一致していることを確かめてから行う（一致しなければ何もせずに止まる）。
udx のツリーは元のコミットのものをそのまま使うので、両端が固定点と同じであることは変わらない（最後に確かめる）。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PREP = BASE / "prep"
NAME = {"2020-v1": "2020年度（v1）", "2020-v2": "2020年度（v2）", "2022": "2022年度", "2023": "2023年度", "2024": "2024年度", "2025": "2025年度"}


def git(*a, env=None, input=None):
    r = subprocess.run(["git", "-C", str(PREP), *a], capture_output=True, text=True, input=input, env={**os.environ, **(env or {})})
    if r.returncode:
        sys.exit(f"git {' '.join(a)}\n{r.stderr}")
    return r.stdout.strip()


def main():
    old, new = sys.argv[1:3]
    b = f"{old}_{new}"
    texts = json.loads((BASE / "build" / f"texts_{old}_{new}.json").read_text(encoding="utf-8"))
    commits = git("rev-list", "--reverse", f"stages/{b}").split()
    stages = commits[1:]
    dirs = git("ls-tree", "--name-only", f"stages/{b}:records/{b}/").split()
    if len(stages) != len(texts) or len(dirs) != len(texts):
        sys.exit(f"{b}：段階の数が合わない（段階 {len(stages)}、記録 {len(dirs)}、文面 {len(texts)}）")
    for d, t in zip(dirs, texts):
        if d != f"{t['number']:03d}_{t['slug']}":
            sys.exit(f"{b}：記録のフォルダ名が合わない（{d} と {t['number']:03d}_{t['slug']}）")
    idx = PREP / ".git" / f"index-retext-{b}"
    env = {"GIT_INDEX_FILE": str(idx)}
    blobs = []
    for d, t in zip(dirs, texts):
        oldj = json.loads(git("show", f"stages/{b}:records/{b}/{d}/step.json"))
        if t["rows"] and "建物" in oldj.get("counts", {}) and "建物" in t["counts"] and oldj["counts"]["建物"] != t["counts"]["建物"]:
            sys.exit(f"{b}：{d} の棟数が合わない（{oldj['counts']['建物']} と {t['counts']['建物']}）")
        newj = {"boundary": f"{NAME[old]} → {NAME[new]}", "number": t["number"], "title": t["title"], "group": t["group"], "kind": t["kind"],
                "description": t["body"], "counts": oldj["counts"]}
        blobs.append(git("hash-object", "-w", "--stdin", input=json.dumps(newj, ensure_ascii=False, indent=1) + "\n"))
    parent = commits[0]
    for i, (c, t) in enumerate(zip(stages, texts)):
        idx.unlink(missing_ok=True)
        git("read-tree", c, env=env)
        for j in range(i + 1):
            git("update-index", "--cacheinfo", f"100644,{blobs[j]},records/{b}/{dirs[j]}/step.json", env=env)
        tree = git("write-tree", env=env)
        if git("rev-parse", f"{tree}:udx") != git("rev-parse", f"{c}:udx"):
            sys.exit(f"{b}：{dirs[i]} で udx が変わった（差し替えを中止）")
        parent = git("commit-tree", tree, "-p", parent, "-m", f"{t['title']}\n\n{t['body']}")
    idx.unlink(missing_ok=True)
    ok = git("rev-parse", f"{parent}:udx") == git("rev-parse", f"fixed/{new}:udx") and git("rev-parse", f"{commits[0]}:udx") == git("rev-parse", f"fixed/{old}:udx")
    if not ok:
        sys.exit(f"{b}：両端が固定点と一致しない（差し替えを中止）")
    git("update-ref", f"refs/heads/stages/{b}", parent)
    print(f"{b}：{len(texts)} 段階の文面を差し替えた（両端は固定点と一致）")


if __name__ == "__main__":
    main()

"""受け渡し用の一式を組み立てる（Windows でも Mac でも、このフォルダだけで積み上げを最後まで行える）。

  python3 official/tools/make_handoff.py <出力先のフォルダ> [--winbin <Windows 用の配布物の zip を置いたフォルダ>]

入れるもの：go.py・replay.py・merge3.py・start.cmd／prep.git（準備用リポの写し）／city_overlay／city_template_snapshot／releases.json／
expected.json（予行の記録）／forbidden.local.txt／tools_repo／selftest（仮のデータの一式）／bin/win-amd64・win-arm64（Python・git・gh）／
kit_manifest.json（全ファイルの大きさと SHA-256）／手順書.html（docs/作業手順書.html の写し）。
組み立ての前に、予行の記録が最後まで揃っていることを確かめる。
"""
import hashlib
import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
START = ("@echo off\r\nchcp 65001 >nul\r\nsetlocal\r\nset \"K=%~dp0\"\r\n"
         "if /I \"%PROCESSOR_ARCHITECTURE%\"==\"ARM64\" (set \"A=arm64\") else (set \"A=amd64\")\r\n"
         "if not exist \"%K%bin\\win-%A%\\python\\python.exe\" (echo bin\\win-%A% not found. Copy the whole folder again. & pause & exit /b 1)\r\n"
         "set \"PATH=%K%bin\\win-%A%\\git\\cmd;%K%bin\\win-%A%\\gh;%K%bin\\win-%A%\\python;%PATH%\"\r\n"
         "set PYTHONUTF8=1\r\nset PYTHONIOENCODING=utf-8\r\n"
         "\"%K%bin\\win-%A%\\python\\python.exe\" -X utf8 \"%K%go.py\" %*\r\n"
         "echo.\r\npause\r\n")
GUIDE = "作業手順書.html"      # 手順書は projects/taito/docs のものを、一式に「手順書.html」として入れる



def unzip(src, dst, strip=0):
    with zipfile.ZipFile(src) as z:
        for n in z.namelist():
            parts = n.split("/")[strip:]
            if not parts or n.endswith("/"):
                continue
            p = dst.joinpath(*parts)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(z.read(n))


def main():
    args = sys.argv[1:]
    winbin = None
    if "--winbin" in args:
        i = args.index("--winbin")
        winbin = Path(args[i + 1]).resolve()
        del args[i:i + 2]
    if len(args) != 1:
        sys.exit(__doc__)
    dst = Path(args[0]).resolve()
    run = sorted((BASE / "build").glob("run_*"))[-1]
    exp = json.loads((run / "expected.json").read_text(encoding="utf-8"))
    conf = json.loads((BASE / "releases.json").read_text(encoding="utf-8"))
    texts = json.loads((BASE / "city_overlay" / "pr_texts.json").read_text(encoding="utf-8"))
    until = "2025" if exp["steps"][-1]["title"] != texts["intro_title"] else None       # 導入の手順を含まない正解表なら、v2025.0.0 までの一式として作る
    if set(exp["tags"]) != {r["tag"] for r in conf["releases"]} or (until and "仕上げ：" not in exp["steps"][-1]["title"]):
        sys.exit("予行の記録（expected.json）が最後まで揃っていない。")
    self_kit = BASE / "ghtest" / "selftest_kit"
    if not (self_kit / "expected.json").exists():
        sys.exit(f"自己診断用の一式がない：{self_kit}（make_dummy.py で作り、手元の予行で expected.json を作る）")
    if dst.exists():
        sys.exit(f"{dst} が既にある。消すか、別の場所を指定する。")
    dst.mkdir(parents=True)
    for n in ("go.py", "replay.py", "merge3.py"):
        shutil.copy(BASE / "tools" / n, dst / n)
    for n in ("city_overlay", "city_template_snapshot", "tools_repo"):
        shutil.copytree(BASE / n, dst / n, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
    shutil.copy(BASE / "releases.json", dst / "releases.json")
    shutil.copy(BASE / "forbidden.local.txt", dst / "forbidden.local.txt")
    shutil.copy(run / "expected.json", dst / "expected.json")
    guide = BASE.parent / "docs" / GUIDE
    if not guide.exists():
        sys.exit(f"手順書（docs/{GUIDE}）がない")
    sys.path.insert(0, str(BASE / "tools"))
    from replay import forbidden
    text = guide.read_text(encoding="utf-8")
    hit = [l.strip()[:80] for l in text.splitlines() if forbidden().search(l)]
    if hit:
        sys.exit(f"手順書に、出てはいけない文字列がある：{hit[:3]}")
    (dst / "手順書.html").write_text(text, encoding="utf-8")
    (dst / "start.cmd").write_bytes(START.encode("ascii"))
    if until:
        (dst / "until.txt").write_text(until + "\n", encoding="utf-8")
    # 自己診断用の一式（スクリプトの写しは入れない。本体のものを使う）
    shutil.copytree(self_kit, dst / "selftest", ignore=shutil.ignore_patterns("go.py", "replay.py", "merge3.py", "tools_repo", "forbidden.local.txt", "__pycache__", ".DS_Store"))
    # prep.git：必要なブランチだけを持つ bare リポ（オブジェクトは写す）
    subprocess.run(["git", "init", "-q", "--bare", str(dst / "prep.git")], check=True)
    shutil.rmtree(dst / "prep.git" / "objects")
    shutil.copytree(BASE / "prep" / ".git" / "objects", dst / "prep.git" / "objects")
    shutil.rmtree(dst / "prep.git" / "hooks", ignore_errors=True)
    refs = subprocess.run(["git", "-C", str(BASE / "prep"), "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/fixed", "refs/heads/release", "refs/heads/stages", "refs/heads/aux"],
                          capture_output=True, text=True, check=True).stdout.splitlines()
    subprocess.run(["git", "-C", str(dst / "prep.git"), "pack-refs", "--all"], check=False)
    (dst / "prep.git" / "packed-refs").write_text("# pack-refs with: peeled fully-peeled sorted \n" + "".join(f"{l}\n" for l in sorted(refs, key=lambda x: x.split()[1])), encoding="utf-8")
    r = subprocess.run(["git", "-C", str(dst / "prep.git"), "fsck", "--connectivity-only"], capture_output=True, text=True)
    # Windows 用の実行環境
    if winbin:
        for arch, py, mg, gh in (("amd64", "python-*-embed-amd64.zip", "MinGit-*-64-bit.zip", "gh_*_windows_amd64.zip"),
                                 ("arm64", "python-*-embed-arm64.zip", "MinGit-*-arm64.zip", "gh_*_windows_arm64.zip")):
            b = dst / "bin" / f"win-{arch}"
            unzip(sorted(winbin.glob(py))[-1], b / "python")
            unzip(sorted(winbin.glob(mg))[-1], b / "git")
            unzip(sorted(winbin.glob(gh))[-1], b / "gh", strip=1)        # zip の中は bin/gh.exe
            (b / "versions.txt").write_text("\n".join(sorted(winbin.glob(x))[-1].name for x in (py, mg, gh)) + "\n", encoding="utf-8")
    # 一覧（コピーの欠け・壊れを、実行の前に見つける）
    files = []
    for p in sorted(dst.rglob("*")):
        if p.is_file():
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 22), b""):
                    h.update(chunk)
            files.append({"path": p.relative_to(dst).as_posix(), "bytes": p.stat().st_size, "sha256": h.hexdigest()})
    kit_id = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:16] + time.strftime("-%Y%m%d%H%M")
    (dst / "kit_manifest.json").write_text(json.dumps({"id": kit_id, "files": files}, ensure_ascii=False) + "\n", encoding="utf-8")
    size = sum(f["bytes"] for f in files) / 1e9
    print(f"{dst}：{size:.1f} GB、{len(files)} ファイル、ブランチ {len(refs)}、手順 {len(exp['steps'])}、リリース {len(exp['tags'])}、"
          f"fsck {'OK' if r.returncode == 0 else r.stderr[:200]}、Windows 用の実行環境 {'あり' if winbin else 'なし'}、一式の番号 {kit_id}")


if __name__ == "__main__":
    main()

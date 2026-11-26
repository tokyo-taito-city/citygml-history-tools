"""正解表（expected.json）を、積み直さずに計算だけで作る。

  python3 official/tools/expected_dry.py --out <expected.json> --tags-from <前の expected.json> [--until 2025]
        [--overlay <city_overlay>] [--stage-ref <境界>=<prep のブランチ> …]

各手順の後の中身は「準備用リポの段階・固定点・付属物」と「リポに置く文書（city_overlay）」から決まる。
本番と同じ replay.py の組み立てをそのまま使い、push・PR・リリースの作成だけを省いて、手元で順に重ねる。数分で終わる。
- 文書（README・NOTICE・LICENSE など）や段階の説明文を直したときは、これで正解表を作り直せば足りる（データの積み直しは要らない）。
- リリースの添付の SHA-256 の一覧（sha256sums_digest）は、建物のデータが変わらない限り同じなので、--tags-from の正解表から引き継ぐ。
  引き継ぐ前に、各タグの建物のデータ（udx）と台帳が、準備用リポのリリース用のものと同じであることを確かめる。
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
BASE = TOOLS.parent
sys.path.insert(0, str(TOOLS))
import replay as R  # noqa: E402


class Dry(R.Replay):
    REF = "refs/dry/main"

    def has_main(self):
        return self.repo.has(self.REF)

    def push_first(self, c):
        self.repo.git("update-ref", self.REF, c)

    def main_head(self):
        return self.repo.git("rev-parse", self.REF)

    def done_titles(self):
        return set(self.repo.git("log", "--first-parent", "--format=%s", self.REF).splitlines())

    def pr(self, branch, tree, title, body):
        head = self.main_head()
        if self.forbidden.search(f"{title}\n\n{body}"):
            raise R.Fatal(f"本文に想定外の文字列：{title}")
        if tree == self.repo.git("rev-parse", f"{head}^{{tree}}"):
            raise R.Fatal(f"変更のない手順：{title}")
        self.check_step(title, tree)
        self.dump.append({"kind": "pr", "title": title, "body": body})
        self.repo.git("update-ref", self.REF, self.repo.git("commit-tree", tree, "-p", head, "-m", title))

    def release(self, fixed):
        r = self.rel[fixed]
        tag, head, rel = r["tag"], self.main_head(), f"refs/prep/release/{fixed}"
        if self.repo.git("rev-parse", f"{head}:{self.data}/udx") != self.repo.git("rev-parse", f"refs/prep/fixed/{fixed}:udx"):
            raise R.Fatal(f"{tag}：main の中身が、その版の公式データ（{fixed}）と一致しない")
        for d in R.AUX:
            want, have = f"{R.PREP_AUX}/{fixed}:{d}", f"{head}:{self.data}/{d}"
            if self.repo.has(want) != self.repo.has(have) or (self.repo.has(want) and self.repo.git("rev-parse", want) != self.repo.git("rev-parse", have)):
                raise R.Fatal(f"{tag}：main の {d} が公式の付属物と一致しない")
        tree = self.tree(f"{head}^{{tree}}", [(f"{self.data}/udx", f"{rel}:udx"), ("provenance/release/ledger", f"{rel}:release/ledger")])
        old = self.old_tags.get(tag)
        if not old:
            raise R.Fatal(f"{tag}：引き継ぐ元の正解表にタグがない（添付の SHA-256 の一覧は、実際に組み立てた予行の記録から引き継ぐ）")
        self.record["tags"][tag] = {"tree": tree, "sha256sums_digest": old["sha256sums_digest"], "files": old["files"]}
        self.dump.append({"kind": "release", "title": f"{tag}（{r['year']}年度）", "body": self.notes(r)})
        self.say(f"リリース {tag}（中身を計算。添付の一覧は引き継ぎ）")

    def finish(self):
        self.save_record()

    def say(self, s):
        if s.startswith("リリース") or s.startswith("--until"):
            print("  " + s, flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tags-from", required=True)
    ap.add_argument("--overlay", default=str(BASE / "city_overlay"))
    ap.add_argument("--city-template", default=str(BASE / "city_template_snapshot"))
    ap.add_argument("--until")
    ap.add_argument("--forbidden", default=str(BASE / "forbidden.local.txt"))
    ap.add_argument("--dump", help="プルリクエストとリリースの文面を、積む順に書き出すファイル（確認用）")
    ap.add_argument("--stage-ref", action="append", default=[], help="<境界>=<prep のブランチ>：その境界だけ、別のブランチの段階を使う（確かめ用）")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.unlink(missing_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="dry-"))
    try:
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        for k, v in (("user.name", "dry"), ("user.email", "dry@example.invalid"), ("gc.auto", "0")):
            subprocess.run(["git", "-C", str(tmp), "config", k, v], check=True)
        (tmp / ".git" / "objects" / "info" / "alternates").write_text(str(BASE / "prep" / ".git" / "objects") + "\n", encoding="utf-8")
        args = ["--prep", str(BASE / "prep"), "--overlay", a.overlay, "--city-template", a.city_template, "--repo", str(tmp), "--local",
                "--record", str(out), "--forbidden", a.forbidden] + (["--until", a.until] if a.until else [])
        rp = Dry(R.parser().parse_args(args))
        rp.old_tags = json.loads(Path(a.tags_from).read_text(encoding="utf-8"))["tags"]
        rp.dump = []
        rp.fetch_prep()
        for sr in a.stage_ref:
            b, ref = sr.split("=", 1)
            sha = subprocess.run(["git", "-C", str(BASE / "prep"), "rev-parse", ref], capture_output=True, text=True, check=True).stdout.strip()
            rp.repo.git("update-ref", f"refs/prep/stages/{b}", sha)
        rp.run()
        if a.dump:      # プルリクエストとリリースの文面を、積む順に書き出す（確認用）
            Path(a.dump).write_text(json.dumps(rp.dump, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    exp = json.loads(out.read_text(encoding="utf-8"))
    print(f"{out.name}：手順 {len(exp['steps'])}、タグ {len(exp['tags'])}")


if __name__ == "__main__":
    main()

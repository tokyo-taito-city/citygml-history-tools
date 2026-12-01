"""準備済みのスナップショットを、区の公式リポに PR で積む（2020年度から順に、各年度でリリース。最後に 4dcitygml を導入する）。
ふつうは go.py（対話型）から呼ぶ。

  python3 replay.py --prep <prep か bundle を取り込んだリポ> --overlay <city_overlay> --city-template <city-template の中身> --repo <区のリポの clone> --local --record expected.json   # 予行
  python3 replay.py --prep … --overlay … --city-template … --repo <区のリポの clone> --github <owner/repo> --expect expected.json                                           # 本番

流れ：
  1. 最初のコミット（作業中であることだけを書いた短い README と、.gitattributes）。空のリポには PR を出せないので、これだけ main に直接置く。
  2. v2020.0.0 のデータの PR（建物と付属物）→ リリース。
  3. 境界ごとに：段階の PR（1段階 1 PR、マージは merge commit）。最後の F の直前に「付属物の置き換え」の PR。F の後にリリース。
  4. v2025.0.0 のリリースの後に、PR「4dcitygml の導入」（city-template のワークフロー・文書と、都市の設定）。
リリース：main のマージ後のコミットから release/<タグ> を分け、隣接区の建物と台帳（provenance/release/ledger/）を足した1コミットに注釈付きタグを打つ。
  そのタグを取り出して merge3.py で3次メッシュを組み立て、台帳の公式の sha256 と一致したものを zip にしてリリースに添付する。

誤りを防ぐ仕組み：
  - 予行（--record）で、各手順の後の main のツリーと、各タグのツリー・zip の中身の SHA-256 を記録する。本番（--expect）は1手ごとに照合し、違えば止まる。
  - コミットは区のリポのローカルの user.name・user.email で作る（commit-tree）。準備用のコミットは refs/prep/* に取り込むだけで push しない。
  - 本文・名義・記録の文字列を、公開物に現れてはいけない文字列の一覧（手元のファイル、公開しない）で検査する。
  - 途中で止まっても、同じコマンドで続きから再開できる（済んだ手順は main の履歴とタグから判定）。帰属行（Co-Authored-By など）は付けない。
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
GENERIC = [r"prep@localhost", r"/Users/", r"/home/", r"Co-Authored-By", r"Generated with"]
AUX = ("codelists", "metadata", "schemas", "specification")
PREP_AUX = "refs/prep/auxiliary"      # 「aux」は Windows の予約名で、git がその名前のフォルダを作れない。手元の参照と PR のブランチには「auxiliary」を使う
NAME = {"2020-v1": "2020年度（v1）", "2020-v2": "2020年度（v2）", "2022": "2022年度", "2023": "2023年度", "2024": "2024年度", "2025": "2025年度"}
EDITION_LAST = "iur-3.2"
INTRO = re.compile(r"<!-- intro:start -->.*?<!-- intro:end -->\n?", re.S)
FIRST = re.compile(r"<!-- first:start -->.*?<!-- first:end -->\n?", re.S)
MARK = re.compile(r"<!-- (?:intro|first):(?:start|end) -->\n?")
TEMPLATE_SKIP = {"README.md", "LICENSE", "NOTICE", "4dcitygml.json.example", "theme.json.example", ".github/dependabot.yml"}     # dependabot.yml は雛形だけのもの（都市のリポには置かない）
FIRST_FILES = ("README.md", ".gitattributes")      # 積み上げの間に置くのは、短い README と、改行を変換しない設定だけ
INTRO_FILES = ("4dcitygml.json", "theme.json", ".github/CODEOWNERS", "README.md", "NOTICE", "LICENSE", "provenance/yearly/README.md")   # 導入の PR で入る（このほか、city_overlay の docs/ の下にある文書）


def forbidden(path=None):
    """公開物に現れてはいけない文字列。一般的なものに、手元のファイル（公開しない。1行1つの正規表現）の分を足す。"""
    pats = list(GENERIC)
    f = Path(path) if path else TOOLS.parent / "forbidden.local.txt"
    if f.exists():
        pats += [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    return re.compile("|".join(pats), re.I)


def write_lf(path, text):
    """文字を UTF-8・改行 LF のまま書く。Windows の write_text は改行を CR+LF に変えるので、git や GitHub に渡すファイル・公開するファイルには使わない。"""
    Path(path).write_bytes(text.encode("utf-8"))


class Stop(SystemExit):
    """止まる。通信の失敗など、時間をおいて続きからやり直せば直りうるもの。"""


def server_trouble(msg):
    """GitHub の側の不調（5xx・内部エラー）による失敗か。こちらでは直せないので、長めに待って続ける。"""
    return bool(re.search(r"\b50[0234]\b|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Time-?out|remote rejected|RPC failed|unexpected disconnect", str(msg), re.I))


class Fatal(Stop):
    """止まる。中身や設定の問題で、待っても直らないもの（人が見る）。"""


class Repo:
    def __init__(self, path, github):
        self.path, self.github = Path(path).resolve(), github

    def git(self, *args, env=None, text=True, input=None, timeout=3600):
        try:
            r = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, text=text, input=input, timeout=timeout,
                               encoding="utf-8" if text else None, env={**os.environ, **(env or {})})
        except subprocess.TimeoutExpired:
            raise Stop(f"git {' '.join(args[:3])} … が {timeout} 秒で終わらなかった（通信が止まっている可能性）")
        if r.returncode:
            raise Stop(f"git {' '.join(args)}\n{r.stderr if text else r.stderr.decode(errors='replace')}")
        return r.stdout.strip() if text else r.stdout

    def has(self, rev):
        return subprocess.run(["git", "-C", str(self.path), "rev-parse", "-q", "--verify", rev], capture_output=True).returncode == 0

    def gh(self, *args, tries=5, timeout=900, ok_codes=(0,)):
        """gh を呼ぶ。一時的な失敗（回数の制限・通信）は間をあけてやり直す。それでも駄目なら Stop（外側が、つながるのを待って続きから再開する）。"""
        wait = 20
        for i in range(tries):
            try:
                r = subprocess.run(["gh", *args, "--repo", self.github], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
            except subprocess.TimeoutExpired:
                raise Stop(f"gh {' '.join(args[:3])} … が {timeout} 秒で終わらなかった（通信が止まっている可能性）")
            if r.returncode in ok_codes:
                return r.stdout.strip()
            err = r.stderr.lower()
            if i < tries - 1 and any(w in err for w in ("rate limit", "secondary", "timeout", "timed out", "502", "503", "504", "connection", "try again", "not mergeable", "base branch was modified")):
                print(f"    やり直し（{wait} 秒後）：{r.stderr.strip()[:160]}", flush=True)
                time.sleep(wait)
                wait *= 2
                continue
            raise Stop(f"gh {' '.join(args)}\n{r.stderr}")

    def api(self, path, *args, timeout=300, tries=6):
        """REST を呼ぶ（gh api）。一時的な失敗は間をあけてやり直す。"""
        wait = 15
        for i in range(tries):
            try:
                r = subprocess.run(["gh", "api", path, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
            except subprocess.TimeoutExpired:
                r = None
            if r is not None and r.returncode == 0:
                return r.stdout.strip()
            if i < tries - 1:
                time.sleep(wait)
                wait = min(wait * 2, 120)
        raise Stop(f"gh api {path}\n{r.stderr if r is not None else '時間切れ'}")

    def gh_ok(self, *args, timeout=300):
        """gh の成否だけを返す（通信の失敗と「無い」を区別する：通信の失敗は Stop）。"""
        try:
            r = subprocess.run(["gh", *args, "--repo", self.github], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Stop(f"gh {' '.join(args[:3])} … が終わらなかった（通信が止まっている可能性）")
        if r.returncode and not any(w in r.stderr.lower() for w in ("not found", "could not resolve to", "no release", "release not found", "http 404")):
            raise Stop(f"gh {' '.join(args)}\n{r.stderr}")
        return r.returncode == 0


class Replay:
    def __init__(self, a):
        self.a = a
        self.repo = Repo(a.repo, a.github)
        self.prep = Path(a.prep).resolve()
        self.overlay = Path(a.overlay).resolve()
        self.conf = json.loads(Path(a.releases or TOOLS.parent / "releases.json").read_text(encoding="utf-8"))
        self.rel = {r["fixed"]: r for r in self.conf["releases"]}
        self.data = json.loads((self.overlay / "4dcitygml.json").read_text(encoding="utf-8"))["data_dirs"][0]
        self.forbidden = forbidden(a.forbidden)
        self.texts = json.loads((self.overlay / "pr_texts.json").read_text(encoding="utf-8"))
        self.expect = json.loads(Path(a.expect).read_text(encoding="utf-8")) if a.expect else None
        self.record = None
        if a.record:   # 再開のときは、前の分に足す
            f = Path(a.record)
            self.record = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"steps": [], "tags": {}}
        self.pause = float(a.pause)
        self.t0 = time.time()
        self.count = 0

    # -- ツリーの組み立て（作業ツリーは使わない）--
    def tree(self, base, parts=(), files=(), remove=()):
        """base のツリーに、parts [(パス, ツリー or None)] を差し替え、files [(パス, バイト列)] を置き、remove のパスを消したツリー。"""
        idx = self.repo.path / ".git" / "index-replay"
        env = {"GIT_INDEX_FILE": str(idx)}
        idx.unlink(missing_ok=True)
        if base:
            self.repo.git("read-tree", base, env=env)
        for path in remove:
            self.repo.git("rm", "-r", "--cached", "-q", "--ignore-unmatch", "--", path, env=env)
        for path, tree in parts:
            self.repo.git("rm", "-r", "--cached", "-q", "--ignore-unmatch", "--", path, env=env)
            if tree and self.repo.has(tree):
                self.repo.git("read-tree", f"--prefix={path}/", tree, env=env)
        for path, data in files:
            sha = self.repo.git("hash-object", "-w", "--stdin", input=data, text=False).decode().strip()
            self.repo.git("update-index", "--add", "--cacheinfo", f"100644,{sha},{path}", env=env)
        t = self.repo.git("write-tree", env=env)
        idx.unlink(missing_ok=True)
        return t

    def aux_parts(self, fixed):
        return [(f"{self.data}/{d}", f"{PREP_AUX}/{fixed}:{d}") for d in AUX]

    def overlay_file(self, name, phase):
        src = "README.first.md" if (name == "README.md" and phase == "first") else name     # 積み上げの間の README は短い別のもの。最終の README は導入の PR で入る
        data = (self.overlay / src).read_bytes()
        if name == "4dcitygml.json" and self.texts.get("config_name"):      # 仮の一式（自己診断）だけ：旧い形の宣言に版を書き込む。本番の宣言（v2 の形）は、置いてあるとおりに使う
            cfg, out = json.loads(data.decode("utf-8")), {}
            for k, v in cfg.items():
                out[k] = v
                if k == "lang":
                    out["edition"] = EDITION_LAST
            data = (json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode()
        return data

    # -- 照合と記録 --
    def check_step(self, title, tree):
        self.count += 1
        if self.record is not None:
            self.record["steps"] = [x for x in self.record["steps"] if x["title"] != title] + [{"title": title, "tree": tree}]
            self.save_record()
        if self.expect is not None:
            want = next((s["tree"] for s in self.expect["steps"] if s["title"] == title), None)
            if want is None:
                raise Fatal(f"予行の記録にない手順：{title}")
            if want != tree:
                raise Fatal(f"予行と中身が違う：{title}\n  予行 {want}\n  今回 {tree}")

    def check_tag(self, tag, tree, sums):
        digest = hashlib.sha256(sums.encode("utf-8")).hexdigest()
        if self.record is not None:
            self.record["tags"][tag] = {"tree": tree, "sha256sums_digest": digest, "files": sums.count("\n")}
            self.save_record()
        if self.expect is not None:
            want = self.expect["tags"].get(tag)
            if not want or want["tree"] != tree or want["sha256sums_digest"] != digest:
                raise Fatal(f"リリース {tag} が予行と違う")

    def save_record(self):
        if self.record is not None:
            Path(self.a.record).write_text(json.dumps(self.record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # -- main の操作 --
    def has_main(self):
        return bool(self.repo.git("ls-remote", "origin", "refs/heads/main"))

    def push_first(self, c):
        self.repo.git("push", "-q", "origin", f"{c}:refs/heads/main")

    def main_head(self):
        self.repo.git("fetch", "-q", "origin", "main")
        return self.repo.git("rev-parse", "refs/remotes/origin/main")

    def done_titles(self):
        return set(self.repo.git("log", "--first-parent", "--format=%b%n%s", self.main_head()).splitlines())

    def pr(self, branch, tree, title, body):
        head = self.main_head()
        msg = f"{title}\n\n{body}"
        if self.forbidden.search(msg):
            raise Fatal(f"本文に想定外の文字列：{title}")
        if tree == self.repo.git("rev-parse", f"{head}^{{tree}}"):
            raise Stop(f"変更のない PR：{title}")
        self.check_step(title, tree)
        c = self.repo.git("commit-tree", tree, "-p", head, "-m", msg)
        if self.a.github:
            owner = self.a.github.split("/")[0]
            # 前の実行が同じ中身のブランチを置いていれば、それをそのまま使う（置き直すと、GitHub が PR を計算し直す）
            remote = self.repo.git("ls-remote", "origin", f"refs/heads/{branch}").split()
            if remote:
                self.repo.git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
                rc = remote[0]
                if self.repo.git("rev-parse", f"{rc}^{{tree}}") == tree and self.repo.git("rev-parse", f"{rc}^") == head:
                    c = rc
            if not remote or c != remote[0]:
                self.repo.git("push", "-q", "origin", f"+{c}:refs/heads/{branch}")

            def find_pr():      # REST で head から探す（一覧の検索より確実）
                out = self.repo.api(f"repos/{self.a.github}/pulls?head={owner}:{branch}&base=main&state=open", "--jq", r'.[0] | select(.) | "\(.number) \(.html_url)"')
                return out.split() if out else None

            pr_ = find_pr()
            if not pr_:
                d = Path(tempfile.mkdtemp(prefix="pr-"))      # Windows では開いたままのファイルを消せないので、フォルダごと作って消す
                try:
                    write_lf(d / "body.md", body)
                    try:
                        self.repo.gh("pr", "create", "--base", "main", "--head", branch, "--title", title, "--body-file", str(d / "body.md"), tries=1)
                    except Stop as e:      # 大きな PR では、GitHub が 502 を返しながら実際には作成していることがある：出来ているかを確かめる
                        self.say(f"    PR の作成の応答が異常。出来ているかを確かめます：{str(e).strip().splitlines()[-1][:120]}")
                finally:
                    shutil.rmtree(d, ignore_errors=True)
                for _ in range(20):
                    pr_ = find_pr()
                    if pr_:
                        break
                    time.sleep(15)
                if not pr_:
                    raise Stop(f"PR を作成できない：{title}")
            num, url = pr_
            self.test_stop("after_create")
            # マージ：GitHub に頼まず、マージのコミットを作って main に push する（大きな PR では GitHub のマージが時間切れになるため）。
            # PR の head が main に入ると、GitHub は PR を「マージ済み」にする。
            m = self.repo.git("commit-tree", tree, "-p", head, "-p", c, "-m", f"Merge pull request #{num} from {owner}/{branch}\n\n{title}")
            try:
                self.repo.git("push", "-q", "origin", f"{m}:refs/heads/main")
            except Stop:
                if self.repo.git("rev-parse", f"{self.main_head()}^{{tree}}") != tree:      # 応答は失敗でも反映されていることがある
                    raise
            for i in range(40):      # PR が「マージ済み」になるのを待つ（最長 10 分）
                st = self.repo.api(f"repos/{self.a.github}/pulls/{num}", "--jq", ".merged")
                if st == "true":
                    break
                time.sleep(15)
            else:
                raise Stop(f"main には入ったが、PR #{num} が「マージ済み」にならない：{title}")
            subprocess.run(["git", "-C", str(self.repo.path), "push", "-q", "origin", f":refs/heads/{branch}"], capture_output=True, timeout=600)
            time.sleep(self.pause)
        else:   # 予行：GitHub の merge commit の代わり
            self.repo.git("push", "-q", "origin", f"+{c}:refs/heads/{branch}")
            m = self.repo.git("commit-tree", tree, "-p", head, "-p", c, "-m", f"Merge pull request from {branch}\n\n{title}")
            self.repo.git("push", "-q", "origin", f"{m}:refs/heads/main", f":refs/heads/{branch}")
        got = None
        for _ in range(6):      # マージが main に見えるまで少し待つことがある
            got = self.repo.git("rev-parse", f"{self.main_head()}^{{tree}}")
            if got == tree:
                break
            time.sleep(5)
        if got != tree:
            raise Stop(f"マージの後の main の中身が PR と違う：{title}")
        if self.a.github:   # マージのコミットに登録メールが入っていないか（GitHub の設定「メールを非公開にする」が無効だと入る）
            for mail in set(self.repo.git("log", "-1", "--format=%ae%n%ce", "refs/remotes/origin/main").split()):
                if not re.fullmatch(r"(\d+\+)?[^@]+@users\.noreply\.github\.com|noreply@github\.com", mail):
                    raise Fatal("マージのコミットに noreply でないメールが入りました。GitHub の Settings → Emails で「Keep my email addresses private」を有効にし、"
                               "リポを消して空で作り直してから、最初からやり直してください（このまま続けると、すべてのマージにそのメールが残ります）。")
        self.say(f"PR {title}")

    def say(self, s):
        print(f"[{(time.time() - self.t0) / 60:6.1f} 分] {s}", flush=True)

    # -- リリース --
    def test_stop(self, point):
        """試験用：環境変数 REPLAY_TEST_STOP に挙げた箇所で、1回だけ止まる（切れた状態からの再開を確かめる）。"""
        if point in os.environ.get("REPLAY_TEST_STOP", "").split(","):
            mark = self.repo.path / ".git" / f"test-stop-{point}"
            if not mark.exists():
                mark.write_text("1")
                raise Stop(f"試験用の停止（{point}）")

    def release_ok(self, tag, sums):
        """GitHub のリリースが完全か：リリースがあり、zip と SHA256SUMS が上がりきっていて、SHA256SUMS の中身が同じ。"""
        if not self.repo.gh_ok("release", "view", tag):
            return False
        assets = json.loads(self.repo.gh("release", "view", tag, "--json", "assets", "--jq", ".assets"))
        names = {x["name"]: x for x in assets if x.get("state", "uploaded") == "uploaded" and x.get("size", 0) > 0}
        if f"taito_bldg_{tag}.zip" not in names or "SHA256SUMS" not in names:
            return False
        try:
            r = subprocess.run(["gh", "release", "download", tag, "--repo", self.a.github, "--pattern", "SHA256SUMS", "--output", "-"], capture_output=True, timeout=600)
        except subprocess.TimeoutExpired:
            raise Stop("SHA256SUMS の取得が終わらなかった（通信が止まっている可能性）")
        if r.returncode:
            raise Stop(f"SHA256SUMS を取得できない\n{r.stderr.decode(errors='replace')}")
        return r.stdout.decode("utf-8").replace("\r\n", "\n") == sums

    def publish_release(self, tag, r, asset, sums_file, sums):
        """リリースを作る。途中まで出来ていれば、足りない添付だけを上げ直す。"""
        notes = sums_file.parent / "notes.md"
        write_lf(notes, self.notes(r))
        if not self.repo.gh_ok("release", "view", tag):
            self.repo.gh("release", "create", tag, "--verify-tag", "--title", f"{tag}（{r['year']}年度）", "--notes-file", str(notes))
        self.test_stop("after_release")
        self.repo.gh("release", "upload", tag, str(asset), str(sums_file), "--clobber", timeout=6 * 3600)
        if not self.release_ok(tag, sums):
            raise Stop(f"リリース {tag} の添付が揃っていない")

    def release(self, fixed):
        r = self.rel[fixed]
        tag = r["tag"]
        head = self.main_head()
        rel = f"refs/prep/release/{fixed}"
        on_remote = bool(self.repo.git("ls-remote", "--tags", "origin", f"refs/tags/{tag}"))
        if on_remote and not self.a.github:
            self.say(f"リリース {tag} は済み")
            return
        done_mark = self.repo.path / ".git" / f"release-ok-{tag}"
        if on_remote and done_mark.exists() and self.repo.gh_ok("release", "view", tag):      # この作業用フォルダで仕上げて確かめ済み
            self.say(f"リリース {tag} は済み")
            return
        if on_remote:
            self.repo.git("fetch", "-q", "origin", f"+refs/tags/{tag}:refs/tags/{tag}")
        else:
            if self.repo.git("rev-parse", f"{head}:{self.data}/udx") != self.repo.git("rev-parse", f"refs/prep/fixed/{fixed}:udx"):
                raise Fatal(f"{tag}：main の中身が、その版の公式データ（{fixed}）と一致しない")
            for d in AUX:
                want, have = f"{PREP_AUX}/{fixed}:{d}", f"{head}:{self.data}/{d}"
                if self.repo.has(want) != self.repo.has(have) or (self.repo.has(want) and self.repo.git("rev-parse", want) != self.repo.git("rev-parse", have)):
                    raise Fatal(f"{tag}：main の {d} が公式の付属物と一致しない")
        tmp = Path(tempfile.mkdtemp(prefix="replay-"))
        try:
            if on_remote:      # 前の実行でタグは置けている：タグから組み立て直して照合し、リリースが完全でなければ仕上げる
                commit = self.repo.git("rev-parse", f"{tag}^{{commit}}")
                tree = self.repo.git("rev-parse", f"{tag}^{{tree}}")
            else:
                tree = self.tree(f"{head}^{{tree}}", [(f"{self.data}/udx", f"{rel}:udx"), ("provenance/release/ledger", f"{rel}:release/ledger")])
                commit = self.repo.git("commit-tree", tree, "-p", head, "-m",
                                       f"リリース {tag}：隣接区の建物及び3次メッシュの組立てに用いる台帳の追加\n\n公式データ（{r['dataset']}）の3次メッシュのファイルに含まれる隣接区の建物を、公式データのとおりに追加するものです。併せて、3次メッシュのファイルの組立てに用いる台帳（provenance/release/ledger/）を追加します。")
            asset, sums = self.build_zip(commit, tag, tmp)       # 組み立てて公式と照合し、合ってからタグを打つ
            self.check_tag(tag, tree, sums)
            if not on_remote:
                write_lf(tmp / "msg", f"{tag}\n\n" + self.notes(r))
                if self.repo.has(f"refs/tags/{tag}"):
                    self.repo.git("tag", "-d", tag)
                self.repo.git("tag", "-a", tag, commit, "-F", str(tmp / "msg"))
                self.repo.git("push", "-q", "origin", f"+{commit}:refs/heads/release/{tag}", f"refs/tags/{tag}")
                self.test_stop("after_tag")
            if self.a.github:
                if on_remote and self.release_ok(tag, sums):
                    done_mark.write_text("ok")
                    self.say(f"リリース {tag} は済み（添付まで確認）")
                    return
                self.publish_release(tag, r, asset, tmp / "SHA256SUMS", sums)
                done_mark.write_text("ok")
            elif self.a.keep_zip:
                Path(self.a.keep_zip).mkdir(parents=True, exist_ok=True)
                shutil.copy(asset, Path(self.a.keep_zip) / asset.name)
                shutil.copy(tmp / "SHA256SUMS", Path(self.a.keep_zip) / f"SHA256SUMS_{tag}")
            self.save_record()
            if not self.a.github:     # 予行：push 先を詰めてディスクを空ける
                url = self.repo.git("remote", "get-url", "origin")
                subprocess.run(["git", "-C", url, "gc", "-q", "--prune=now"], capture_output=True)
            self.say(f"リリース {tag}（zip {asset.stat().st_size / 1e6:,.0f} MB、{sums.count(chr(10)):,} ファイルが公式と一致）")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def build_zip(self, commit, tag, tmp):
        src, out = tmp / "src", tmp / "out"
        src.mkdir()
        # 取り出しは流しながら行う（全体をメモリに載せない。2GB を超える版があり、メモリの少ないコンピューターでは載せきれない）
        with open(tmp / "archive.err", "wb") as ef:
            p = subprocess.Popen(["git", "-C", str(self.repo.path), "archive", "--format=tar", commit], stdout=subprocess.PIPE, stderr=ef)
            try:
                with tarfile.open(fileobj=p.stdout, mode="r|") as t:
                    t.extractall(src, **({"filter": "fully_trusted"} if hasattr(tarfile, "fully_trusted_filter") else {}))      # 3.12 以降の警告を出さない（中身は自分のリポのもの）
            except (tarfile.TarError, OSError) as e:
                p.kill()
                p.wait()
                raise Stop(f"git archive {commit} の中身を取り出せない：{e}\n{(tmp / 'archive.err').read_text(encoding='utf-8', errors='replace')}")
            finally:
                p.stdout.close()
            rc = p.wait()
        if rc:
            raise Stop(f"git archive {commit}\n{(tmp / 'archive.err').read_text(encoding='utf-8', errors='replace')}")
        # -X utf8：同梱の Python（Windows）は環境変数 PYTHONUTF8・PYTHONIOENCODING を読まないことがあり、そのままだと出力が cp932 になって読めない
        r = subprocess.run([sys.executable, "-X", "utf8", str(TOOLS / "merge3.py"), "--move-images", "--repo", str(src), str(out)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
        if r.returncode:
            if "不一致" in r.stdout:
                raise Fatal(f"{tag}：3次メッシュの組み立てが公式と一致しない\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
            raise Stop(f"{tag}：3次メッシュの組み立てが途中で失敗した（ファイルの操作の失敗など。やり直す）\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
        shutil.rmtree(src, ignore_errors=True)
        sums = []
        # 並び順は、パスの各部分の文字の順（大文字と小文字を区別する）に固定する。Path のままで並べると、Windows では大文字と小文字を区別しない順になり、
        # 一覧の並びが変わって予行の記録と一致しなくなる（2023年度以降の画像のファイル名で起きる）
        def order(p):
            return p.relative_to(out).parts

        for p in sorted((out / "udx" / "bldg").rglob("*"), key=order):
            if p.is_file():
                sums.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out).as_posix()}")
        text = "\n".join(sums) + "\n"
        write_lf(tmp / "SHA256SUMS", text)      # 公開する一覧：改行は LF（CR+LF だと sha256sum -c で照合できない）
        name = f"taito_bldg_{tag}.zip"
        with zipfile.ZipFile(tmp / name, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for p in sorted(out.rglob("*"), key=order):
                if p.is_file():
                    z.write(p, p.relative_to(out).as_posix())
        shutil.rmtree(out, ignore_errors=True)
        return tmp / name, text

    def notes(self, r):
        d = r["ckan_created"][:10].split("-")
        return (f"{r['year']}年度の公式データ（{r['dataset']}、{int(d[0])}年{int(d[1])}月{int(d[2])}日公開）に相当する版です。\n"
                f"添付ファイルは、公式データのうち台東区に係る建物ファイル及びテクスチャ画像と完全に一致します（SHA256SUMS により確認可能）。\n"
                f"出典：{r['ckan']}\n")

    # -- 全体 --
    def plan(self):
        """これから行う手順の数（表示用）。"""
        n = 2
        for old, new in self.conf["boundaries"]:
            n += len(self.repo.git("rev-list", f"refs/prep/stages/{old}_{new}").split()) - 1 + 1
        return n + 1, len(self.conf["releases"])

    def prep_refs(self):
        """準備用リポの参照を、git を介さずにファイルから読む。→ {手元の参照の名前: コミット}。読めるのは、準備用リポのオブジェクトをこの clone が
        alternates で参照しているとき（go.py の作業用フォルダ）だけ。それ以外は None（fetch で取り込む）。
        git に準備用リポを開かせないので、フォルダの所有者の検査、zip の展開で空のフォルダ（refs）が失われた場合、Windows の予約名（aux）の影響を受けない。"""
        gitdir = self.prep / ".git" if (self.prep / ".git").is_dir() else self.prep
        try:
            alts = [Path(l.strip()).resolve() for l in (self.repo.path / ".git" / "objects" / "info" / "alternates").read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            return None
        if (gitdir / "objects").resolve() not in alts:
            return None
        found = {}
        try:
            lines = (gitdir / "packed-refs").read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            m = re.fullmatch(r"([0-9a-f]{40}) (refs/heads/\S+)", line.strip())
            if m:
                found[m.group(2)] = m.group(1)
        heads = gitdir / "refs" / "heads"
        for top, _, names in os.walk(heads):      # 1つ1ファイルで置かれた参照（packed-refs より新しい）。読めないものは packed-refs の値のまま
            for n in names:
                p = Path(top) / n
                try:
                    sha = p.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeDecodeError):
                    continue
                if re.fullmatch(r"[0-9a-f]{40}", sha):
                    found["refs/heads/" + p.relative_to(heads).as_posix()] = sha
        out = {}
        for name, sha in found.items():
            kind, _, rest = name[len("refs/heads/"):].partition("/")
            if rest and kind in ("fixed", "release", "stages", "aux"):
                out[f"{PREP_AUX}/{rest}" if kind == "aux" else f"refs/prep/{kind}/{rest}"] = sha
        return out or None

    def fetch_prep(self):
        refs = self.prep_refs()
        if refs:      # オブジェクトは alternates で見えているので、参照を置くだけでよい（無いコミットを指す参照は update-ref が拒む）
            self.repo.git("update-ref", "--stdin", input="".join(f"update {n} {s}\n" for n, s in sorted(refs.items())).encode(), text=False)
            return
        self.repo.git("fetch", "-q", "--no-tags", str(self.prep), "+refs/heads/fixed/*:refs/prep/fixed/*", "+refs/heads/release/*:refs/prep/release/*",
                      "+refs/heads/stages/*:refs/prep/stages/*", f"+refs/heads/aux/*:{PREP_AUX}/*")

    def lock(self):
        """同じ作業用フォルダで2つ同時に動かさない（もう1つのターミナルから重ねて起動する誤りを防ぐ）。OS のファイルの排他ロックを使う。"""
        self._lock = open(self.repo.path / ".git" / "replay.lock", "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self._lock.seek(0)
                msvcrt.locking(self._lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._lock.close()
            self._lock = None
            raise Stop("すでに実行中です。先に動いているものが終わるのを待つか、止めてからやり直してください。")

    def unlock(self):
        if getattr(self, "_lock", None):
            self._lock.close()      # 閉じるとロックは外れる（プロセスが落ちても OS が外す）
            self._lock = None

    def run(self):
        self.lock()
        try:
            self._run()
        finally:
            self.unlock()

    def _run(self):
        name, email = self.repo.git("config", "--local", "user.name"), self.repo.git("config", "--local", "user.email")
        if self.forbidden.search(f"{name} <{email}>"):
            raise Fatal(f"名義が想定外：{name} <{email}>")
        refs = self.prep_refs()
        if (refs and not all(self.repo.has(n) for n in refs)) or not self.repo.has(f"refs/prep/stages/{self.conf['boundaries'][-1][0]}_{self.conf['boundaries'][-1][1]}"):
            self.fetch_prep()      # 前の実行が途中まで取り込んで止まっている場合も、足りない分を取り込む
        first = self.conf["boundaries"][0][0]

        if not self.has_main():
            files = [(n, self.overlay_file(n, "first")) for n in FIRST_FILES]
            t = self.tree(None, files=files)
            title = "最初のコミット：README"
            self.check_step(title, t)
            c = self.repo.git("commit-tree", t, "-m", f"{title}\n\nデータは含みません。以後の変更は、プルリクエストにより反映します。")
            self.push_first(c)
            self.say(title)
        done = self.done_titles()

        r0 = self.rel[first]
        title = f"{r0['tag']} のデータ：{NAME[first]}の公式データ（台東区の建物）"
        if title not in done:
            head = self.main_head()
            self.pr(f"data/{r0['tag']}", self.tree(f"{head}^{{tree}}", [(f"{self.data}/udx", f"refs/prep/fixed/{first}:udx")] + self.aux_parts(first)), title,
                    f"## 1　概要\n\n{NAME[first]}の公式データのうち、台東区の建物（建物 ID が 13106- で始まるもの）を登録するものです。\n\n"
                    f"## 2　登録内容\n\n（1）建物のデータは、公式データの3次メッシュのファイルを4次メッシュのファイルに分けて登録します。建物の記載は、公式データのとおりです。\n\n"
                    f"（2）公式データのコードリスト、メタデータ及び製品仕様書を、併せて登録します。\n\n"
                    f"## 3　出典\n\n{r0['dataset']}（G空間情報センター「{r0['ckan_resource_name']}」、{r0['ckan_created'][:10]} 公開）\n\n{r0['ckan']}\n\n"
                    f"## 4　検証\n\n本件の後の状態に隣接区の建物を加えて3次メッシュのファイルに組み立てたものが、公式データと完全に一致することを、リリース {r0['tag']} において確認します。")
        self.release(first)

        for old, new in self.conf["boundaries"]:
            b = f"{old}_{new}"
            commits = self.repo.git("rev-list", "--reverse", f"refs/prep/stages/{b}").split()
            for k, c in enumerate(commits[1:], 1):
                subject = self.repo.git("log", "-1", "--format=%s", c)
                body = self.repo.git("log", "-1", "--format=%b", c)
                if k == len(commits) - 1:
                    self.aux_pr(old, new, b, done)
                title = f"[{NAME[old]} → {NAME[new]}] {k:03d} {subject}"
                if title in done:
                    continue
                head = self.main_head()
                tree = self.tree(f"{head}^{{tree}}", [(f"{self.data}/udx", f"{c}:udx"), (f"provenance/yearly/{b}", f"{c}:records/{b}")])
                self.pr(f"stage/{b}/{k:03d}", tree, title, body + f"\n\n記録：`provenance/yearly/{b}/`")
            self.release(new)
            if self.a.until == new:
                self.say(f"--until {new} で停止（その後の手順は行わない）")
                self.finish()
                return
        self.intro(done)
        self.finish()

    def aux_pr(self, old, new, b, done):
        title = f"[{NAME[old]} → {NAME[new]}] 付属物（コードリスト・メタデータ・スキーマ・仕様書）の置き換え"
        if title in done:
            return
        head = self.main_head()
        tree = self.tree(f"{head}^{{tree}}", self.aux_parts(new))
        if tree == self.repo.git("rev-parse", f"{head}^{{tree}}"):
            return
        stat = self.repo.git("diff", "--name-status", f"{head}^{{tree}}", tree).splitlines()
        cnt = {s: sum(1 for l in stat if l.startswith(s)) for s in "AMD"}
        self.pr(f"auxiliary/{b}", tree, title,
                f"## 1　概要\n\nコードリスト、メタデータ、スキーマ及び製品仕様書を、{NAME[new]}の公式データのものに置き換えるものです。建物のデータに変更はありません。\n\n"
                f"## 2　変更内容\n\n対象は、`codelists/`、`metadata/`、`schemas/` 及び `specification/` の各フォルダです。内容は、公式データのとおりです。\n\n"
                f"## 3　対象件数\n\n追加 {cnt['A']:,} ファイル、変更 {cnt['M']:,} ファイル、削除 {cnt['D']:,} ファイル\n\n"
                f"## 4　利用上の留意事項\n\nコードリストの内容が変更された場合、同一のコードであっても、その意味が異なることがあります。当該変更は、建物のデータの差分には現れません。")

    def intro(self, done):
        title = self.texts["intro_title"]
        if title in done:
            return
        ct = Path(self.a.city_template).resolve()
        info = json.loads((ct / ".source.json").read_text(encoding="utf-8")) if (ct / ".source.json").exists() else {}
        files = []
        for p in sorted(ct.rglob("*")):
            rel = p.relative_to(ct).as_posix()
            if p.is_file() and rel not in TEMPLATE_SKIP and not rel.startswith(".git/") and rel != ".source.json" and p.name not in (".DS_Store", "Thumbs.db", "desktop.ini"):      # OS が勝手に置くファイルは入れない
                files.append((rel, p.read_bytes()))
        extra = tuple(q.relative_to(self.overlay).as_posix() for q in sorted((self.overlay / "docs").rglob("*"), key=lambda q: q.relative_to(self.overlay).parts)
                      if q.is_file() and q.suffix == ".md") if (self.overlay / "docs").is_dir() else ()      # 区の側で足す文書（日本語の手引きなど）
        it = self.overlay / ".github" / "ISSUE_TEMPLATE"      # Issue を開く画面の案内（区の言葉と問い合わせ先にしたもの。雛形の同じ名前のファイルに置き換わる）
        extra += tuple(q.relative_to(self.overlay).as_posix() for q in sorted(it.iterdir()) if q.is_file() and q.name not in (".DS_Store", "Thumbs.db", "desktop.ini")) if it.is_dir() else ()
        for n in INTRO_FILES + extra:
            dst = self.texts.get("config_name", n) if n == "4dcitygml.json" else n     # 置くときの名前（試験では別の名前にできる）
            files = [f for f in files if f[0] != dst] + [(dst, self.overlay_file(n, "intro"))]
        head = self.main_head()
        tree = self.tree(f"{head}^{{tree}}", files=files)
        if self.a.github:   # 非公開の間はワークフローを動かさない（公開後に有効にする）
            r = subprocess.run(["gh", "api", "-X", "PUT", f"repos/{self.a.github}/actions/permissions", "-F", "enabled=false"], capture_output=True, text=True, encoding="utf-8")
            if r.returncode:
                raise Stop(f"Actions を無効にできない（リポの Settings → Actions → General で Disable actions にしてから再開する）\n{r.stderr}")
        src = f"（{info.get('repo', '')} のコミット `{info['commit']}`）" if info.get("commit") else ""
        self.pr("setup/intro", tree, title, self.texts["intro_body"].replace("{src}", src).replace("{edition}", EDITION_LAST))

    def finish(self):
        self.save_record()
        for ref in self.repo.git("for-each-ref", "--format=%(refname)", "refs/prep").splitlines():
            self.repo.git("update-ref", "-d", ref)
        self.repo.git("fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*", "--tags")
        bad = []
        for line in self.repo.git("log", "--remotes=origin", "--tags", "--format=%H%x09%an <%ae>%x09%cn <%ce>%x09%B").split("\n"):
            if self.forbidden.search(line):
                bad.append(line[:200])
        tags = self.repo.git("for-each-ref", "refs/tags", "--format=%(taggername) %(taggeremail) %(contents)")
        if self.forbidden.search(tags):
            bad.append("タグ")
        refs = ["refs/remotes/origin/main"] + self.repo.git("for-each-ref", "--format=%(refname)", "refs/tags").splitlines()
        for ref in refs:
            r = subprocess.run(["git", "-C", str(self.repo.path), "grep", "-I", "-l", "-i", "-E", self.forbidden.pattern,
                                ref, "--", "provenance", "README.md", "NOTICE", "LICENSE", "4dcitygml.json", ".github/CODEOWNERS"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            if r.stdout.strip():
                bad.append(f"{ref}：{r.stdout.splitlines()[:3]}")
        names = sorted(set(self.repo.git("log", "--remotes=origin", "--tags", "--format=%an <%ae>%n%cn <%ce>").splitlines()))
        if self.a.github:   # GitHub の上の履歴：メールはすべて noreply であること（マージのコミットに登録メールが入る設定を見つける）
            for n in names:
                if not re.search(r"<(\d+\+)?[^@<>]+@users\.noreply\.github\.com>$|<noreply@github\.com>$", n):
                    bad.append(f"noreply でないメール：{n}")
        print("コミットの名義：" + "、".join(names))
        print("名義・本文・記録の検査：" + ("合格" if not bad else f"不合格 {bad[:5]}"))
        print(f"手順 {self.count}、所要 {(time.time() - self.t0) / 60:.1f} 分")
        if bad:
            raise Fatal("名義・本文・記録の検査が不合格")


def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prep", required=True, help="準備用リポ（または bundle を取り込んだリポ）")
    ap.add_argument("--overlay", required=True, help="区のリポに置く設定・文書（city_overlay）")
    ap.add_argument("--city-template", required=True, help="city-template の中身（導入の PR に使う）")
    ap.add_argument("--repo", required=True, help="区のリポの clone（origin が push 先）")
    ap.add_argument("--releases")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--local", action="store_true", help="予行：origin は手元の bare リポ")
    g.add_argument("--github", help="本番：owner/repo")
    ap.add_argument("--record", help="予行：各手順の後の中身を記録するファイル")
    ap.add_argument("--expect", help="本番：予行の記録と1手ごとに照合する")
    ap.add_argument("--keep-zip", help="予行：組み立てた zip を残すディレクトリ")
    ap.add_argument("--forbidden", help="公開物に現れてはいけない文字列の一覧（既定：official/forbidden.local.txt）")
    ap.add_argument("--pause", default="2", help="本番：PR ごとの待ち時間（秒）")
    ap.add_argument("--until", help="この版のリリースまでで止める")
    return ap


def main():
    a = parser().parse_args()
    rp = Replay(a)
    try:
        rp.run()
    except Stop:
        rp.save_record()
        raise


if __name__ == "__main__":
    main()

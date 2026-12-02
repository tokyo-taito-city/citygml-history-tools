"""区の公式リポへの積み上げを、はじめから終わりまで自動で進める（入口はこれ1本）。

  Windows：start.cmd をダブルクリック        Mac：python3 go.py

人が行うのは、①ブラウザでのログイン（未ログインのとき）と、②リポの名前を1回入力して確認すること、だけ。
その後は、一式の点検 → 仮のデータでの自己診断 → 本番の積み上げ（最初のコミットから、各年度のリリースまで）→ 道具のリポ、
を続けて行う。回線が切れたりスリープしたりしたときは、つながるのを待って自動で続きから進む。ウィンドウを閉じた・電源が落ちたときは、
同じ方法でもう一度起動すると続きから進む（Windows は、再起動の後の次のログオンで自動的に始まる）。公開への切り替えは行わない。

このスクリプトのあるフォルダ（受け渡し用の一式）にあるもの：
  replay.py・merge3.py／prep.git／city_overlay／city_template_snapshot／releases.json／expected.json（予行の記録）／forbidden.local.txt／
  tools_repo／selftest（仮のデータの一式）／kit_manifest.json（一式の中身の一覧）／bin（Windows 用の Python・git・gh）
"""
import base64
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
for _st in (sys.stdout, sys.stderr):      # Windows の端末でも日本語と記号を出せるようにする
    try:
        _st.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
WINDOWS = os.name == "nt"
sys.path.insert(0, str(HERE))
import replay as R  # noqa: E402

R.print = lambda *a, **k: say(" ".join(str(x) for x in a))      # replay.py の表示（やり直しの知らせ、最後の検査の結果）も、記録のファイルに残す

WORK = Path.home() / "taito-official-work"
NEED = ["replay.py", "merge3.py", "prep.git", "city_overlay", "city_template_snapshot", "releases.json", "expected.json", "forbidden.local.txt",
        "tools_repo", "selftest", "kit_manifest.json"]
LOG = None


def say(msg=""):
    print(msg, flush=True)
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


def sh(*cmd, cwd=None, check=False):
    r = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if check and r.returncode:
        stop(f"{' '.join(cmd)}\n{r.stderr.strip()}")
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def stop(msg):
    say(f"\n[止めました] {msg}\n\nもう一度同じ方法で起動すると、済んだところは飛ばして続きから進みます。\n「予行と中身が違う」と出た場合は進めずに、この画面の内容（{LOG}）を準備の担当に伝えてください。")
    sys.exit(1)


def ok(msg):
    say(f"  [OK] {msg}")


def ask(prompt, expect=None):
    """expect を打ち込んだときだけ進む（Enter だけ・別の文字は中止）。"""
    say(f"\n{prompt}")
    v = read()
    if expect is not None and v != expect:
        say("中止しました（何も変更していません）。")
        sys.exit(0)
    return v


# ---- 道具とログイン ----

def ensure_tools():
    for d in (HERE / "bin",):
        if d.is_dir() and str(d) not in os.environ["PATH"].split(os.pathsep):
            os.environ["PATH"] = f"{d}{os.pathsep}{os.environ['PATH']}"
    if shutil.which("git") is None:
        stop("git が見つかりません（Windows は start.cmd から起動してください。Mac はターミナルで xcode-select --install）。")
    exe = "gh.exe" if WINDOWS else "gh"
    for d in (Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        if (d / exe).exists() and str(d) not in os.environ["PATH"].split(os.pathsep):
            os.environ["PATH"] = f"{os.environ['PATH']}{os.pathsep}{d}"
    if shutil.which("gh") is None:
        say("  gh が見つからないので、GitHub の公式の配布物を取得します（管理者の権限は不要）。")
        import platform
        import urllib.request
        import zipfile
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
        with urllib.request.urlopen("https://api.github.com/repos/cli/cli/releases/latest", timeout=60) as r:
            rel = json.load(r)
        suffix = f"_windows_{arch}.zip" if WINDOWS else f"_macOS_{arch}.zip"
        asset = next((a for a in rel["assets"] if a["name"].endswith(suffix)), None)
        if asset is None:
            stop("gh の配布物が見つかりません。https://cli.github.com/ から入れてください。")
        (HERE / "bin").mkdir(exist_ok=True)
        tmp = HERE / "bin" / asset["name"]
        urllib.request.urlretrieve(asset["browser_download_url"], tmp)
        with zipfile.ZipFile(tmp) as z:
            name = next(n for n in z.namelist() if n.endswith("bin/" + exe))
            (HERE / "bin" / exe).write_bytes(z.read(name))
        (HERE / "bin" / exe).chmod(0o755)
        tmp.unlink()
        os.environ["PATH"] = f"{HERE / 'bin'}{os.pathsep}{os.environ['PATH']}"
    _, gv, _ = sh("git", "--version")
    _, hv, _ = sh("gh", "--version")
    ok(f"{gv}、{hv.splitlines()[0] if hv else 'gh'}、Python {sys.version.split()[0]}")


def _scopes():
    _, hdr, _ = sh("gh", "api", "-i", "user")
    m = re.search(r"(?im)^x-oauth-scopes:\s*(.*)$", hdr)
    return {x.strip() for x in (m.group(1) if m else "").split(",") if x.strip()}


def ensure_login(want_delete, org=False):
    scopes = ("workflow,delete_repo" if want_delete else "workflow") + (",admin:org" if org else "")
    need = {"workflow", "repo"} | ({"admin:org"} if org else set())
    if sh("gh", "auth", "token")[0] == 0:      # 手元にログインの情報がある：つながるのを待ってから確かめる（回線切れをログイン切れと取り違えない）
        wait_online()
    code, out, _ = sh("gh", "api", "user")
    if code:
        say("\n  GitHub にログインします。ブラウザが開くので、区のアカウントでログインし、この画面に表示される8桁のコードを入力してください。")
        r = subprocess.run(["gh", "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web", "--scopes", scopes])
        code, out, err = sh("gh", "api", "user")
        if r.returncode or code:
            stop(f"ログインできませんでした。\n{err}")
    me = json.loads(out)
    have = _scopes()
    if not need <= have:
        say("  ログインの権限が足りないので、追加します（ブラウザが開きます。表示されたコードを入力し、Organization の行で Grant を押してから Authorize を押してください）。")
        subprocess.run(["gh", "auth", "refresh", "--hostname", "github.com", "--scopes", scopes])
        have = _scopes()
        if not need <= have:
            stop(f"ログインの権限（{'・'.join(sorted(need))}）が付いていません。")
    return me["login"], me["id"], have


def git_auth():
    """gh のトークンを、このプロセス（と子プロセス）の環境変数だけで git に渡す。設定ファイルやコマンドラインには残さない。"""
    code, token, err = sh("gh", "auth", "token")
    if code or not token:
        stop(f"gh のトークンが取れません。\n{err}")
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    conf = [("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}"),
            ("http.lowSpeedLimit", "1000"), ("http.lowSpeedTime", "180")] + list(GIT_EXTRA.items())      # 毎秒 1KB 未満が3分続いたら、その通信を打ち切る（外側がやり直す）
    # credential.helper を空にする指定は GIT_CONFIG_PARAMETERS で渡す（Windows は空の環境変数を持てず、GIT_CONFIG_VALUE_n を空にすると git が「missing config value」で止まる）
    env = {"GIT_CONFIG_COUNT": str(len(conf)), "GIT_CONFIG_PARAMETERS": "'credential.helper='", "GIT_TERMINAL_PROMPT": "0"}
    for i, (k, v) in enumerate(conf):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    os.environ.update(env)


NEXT = ""
GIT_EXTRA = {}      # 実行中に足す git の設定（tls_check）
TLS_ERR = r"SSL certificate problem|unable to get local issuer certificate|self[- ]signed certificate|certificate verify failed"


def tls_check(clone):
    """Windows：組織のネットワークが通信を検査していると、git が同梱の証明書の一覧では GitHub の証明書を確かめられないことがある（gh は通る）。
    その失敗が出たときだけ、Windows の証明書ストアで確かめる方式（schannel）に切り替えて試す。証明書の検証そのものは無効にしない。"""
    if not WINDOWS or "http.sslBackend" in GIT_EXTRA:
        return
    code, _, err = sh("git", "-C", str(clone), "ls-remote", "origin", "HEAD")
    if not code or not re.search(TLS_ERR, err, re.I):
        return
    GIT_EXTRA["http.sslBackend"] = "schannel"
    git_auth()
    code2, _, err2 = sh("git", "-C", str(clone), "ls-remote", "origin", "HEAD")
    if code2:
        GIT_EXTRA.pop("http.sslBackend", None)
        git_auth()
        say(f"  git が GitHub の証明書を確かめられません（Windows の証明書ストアでも不可）：{err[:200]} ／ {err2[:200]}")
    else:
        ok("git の証明書の検証に、Windows の証明書ストアを使います（同梱の証明書の一覧では確かめられなかったため）")


def wait_online():
    """GitHub につながるまで待つ（回線切れ・スリープ明け）。"""
    told = False
    while True:
        code, _, _ = sh("gh", "api", "rate_limit")
        if code == 0:
            if told:
                say(f"  [{time.strftime('%H:%M')}] つながりました。続きから進めます。")
            return
        if not told:
            say(f"  [{time.strftime('%H:%M')}] GitHub につながりません。つながるまで待ちます（このまま置いておけば、自動で続きから進みます）。")
            told = True
        time.sleep(30)


RESUME_CMD = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "taito-official-resume.cmd"


def autostart(on):
    """Windows：再起動された場合に、次のログオンで自動的に続きから始まるようにする（終わったら外す）。"""
    if not WINDOWS or not (HERE / "start.cmd").exists():
        return
    try:
        if on:
            RESUME_CMD.parent.mkdir(parents=True, exist_ok=True)
            RESUME_CMD.write_bytes(f'@echo off\r\nstart "taito-official" cmd /c "{HERE / "start.cmd"}"\r\n'.encode("mbcs", errors="replace"))
        elif RESUME_CMD.exists():
            RESUME_CMD.unlink()
    except Exception as e:      # 置けなくても積み上げは続ける
        say(f"  （再起動の後の自動再開は設定できませんでした：{e}）")


def keep_awake():
    if WINDOWS:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)      # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        return lambda: ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
    if shutil.which("caffeinate"):
        caf = subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())])
        return caf.terminate
    return lambda: None


# ---- 点検 ----

def check_kit():
    missing = [n for n in NEED if not (HERE / n).exists()]
    if missing:
        stop(f"受け渡しの一式に足りないもの：{'、'.join(missing)}（コピーをやり直してください）")
    man = json.loads((HERE / "kit_manifest.json").read_text(encoding="utf-8"))
    stamp = WORK / "kit_checked.txt"
    if stamp.exists() and stamp.read_text(encoding="utf-8") == man["id"]:
        ok(f"受け渡しの一式は点検済み（{len(man['files'])} ファイル）")
        return
    say(f"  受け渡しの一式を点検しています（{len(man['files'])} ファイル、{sum(f['bytes'] for f in man['files']) / 1e9:.1f}GB。数分かかります）…")
    for f in man["files"]:
        p = HERE / f["path"]
        if not p.is_file() or p.stat().st_size != f["bytes"]:
            stop(f"一式のファイルが欠けているか、大きさが違います：{f['path']}（コピーをやり直してください）")
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 22), b""):
                h.update(chunk)
        if h.hexdigest() != f["sha256"]:
            stop(f"一式のファイルの中身が違います：{f['path']}（コピーをやり直してください）")
    stamp.write_text(man["id"], encoding="utf-8")
    ok("受け渡しの一式は、作ったときと同じ中身")


def preflight(want_delete, org=False):
    say("\n1. 点検")
    ensure_tools()
    check_kit()
    bad = R.forbidden(HERE / "forbidden.local.txt")
    user = getpass.getuser()
    if bad.search(user):
        stop(f"このコンピューターのユーザー（{user}）では実行できません。")
    for key in ("user.name", "user.email"):
        _, v, _ = sh("git", "config", "--global", key)
        if v and bad.search(v):
            stop(f"git の全体設定の {key}（{v}）は、この作業に使えない名義です。`git config --global --unset {key}` で消してください。")
    login, uid, scopes = ensure_login(want_delete, org)
    if bad.search(login):
        stop(f"gh のログイン（{login}）は、この作業に使えないアカウントです。`gh auth logout` のあと、区のアカウントでログインしてください。")
    ok(f"GitHub のログイン：{login}（ID {uid}）")
    free = shutil.disk_usage(Path.home()).free / 1e9
    need = float(os.environ.get("GO_MIN_FREE_GB", "12"))
    if free < need:
        stop(f"ディスクの空きが {free:.0f}GB です。{need:.0f}GB 以上あけてください。")
    ok(f"ディスクの空き：{free:.0f}GB")
    return login, uid, scopes, bad


def releases_done(full, exp):
    """データのリポに、すべてのリリースがあるか（積み上げが最後まで済んでいるか）。"""
    v, _ = repo_info(full)
    return bool(v) and not v.get("isEmpty") and all(sh("gh", "release", "view", t, "--repo", full)[0] == 0 for t in exp["tags"])


def load_kit(kit):
    exp = json.loads((kit / "expected.json").read_text(encoding="utf-8"))
    conf = json.loads((kit / "releases.json").read_text(encoding="utf-8"))
    texts = json.loads((kit / "city_overlay" / "pr_texts.json").read_text(encoding="utf-8"))
    until = (kit / "until.txt").read_text(encoding="utf-8").strip() if (kit / "until.txt").exists() else None      # この版のリリースまでで終える一式（導入は別の回）
    if until and exp["steps"][-1]["title"] == texts["intro_title"]:      # 導入まで含む正解表に差し替えた後は、最後（導入）まで進める（until.txt は前の回のもの）
        until = None
    last_ok = exp["steps"][-1]["title"].startswith("[") and "仕上げ：" in exp["steps"][-1]["title"] if until else exp["steps"][-1]["title"] == texts["intro_title"]
    if set(exp["tags"]) != {r["tag"] for r in conf["releases"]} or not last_ok:
        stop(f"予行の記録（{kit.name}/expected.json）が最後まで揃っていません。")
    exp["_until"] = until
    return exp


# ---- リポ ----

def repo_info(full):
    code, out, err = sh("gh", "repo", "view", full, "--json", "nameWithOwner,isPrivate,isEmpty,viewerPermission,visibility")
    return (json.loads(out), "") if code == 0 else (None, err)


def ensure_repo(full, allow_public=False):
    """リポを確かめる（無ければ空の非公開リポとして作る）。→ 空かどうか。allow_public：公開済みでもよい（道具のリポの更新）。"""
    v, err = repo_info(full)
    if v is None:
        code, _, e2 = sh("gh", "repo", "create", full, "--private")
        if code:
            stop(f"リポ {full} を作れません（Organization でリポを作る権限がない、Organization の名前が違う、など）。\n{e2}")
        for _ in range(10):
            time.sleep(3)
            v, err = repo_info(full)
            if v:
                break
        if v is None:
            stop(f"作ったリポ {full} が見えません。\n{err}")
        ok(f"{full} を作りました（非公開・空）")
    if v["nameWithOwner"].lower() != full.lower():
        stop(f"リポの名前が違います：{v['nameWithOwner']}")
    if not v["isPrivate"] and not allow_public:
        stop(f"{full} は非公開ではありません（{v['visibility']}）。積み上げは非公開のリポで行います。")
    if v["viewerPermission"] != "ADMIN":
        stop(f"{full} の管理者の権限がありません（{v['viewerPermission']}）。")
    return v["isEmpty"]


def _rm_ro(func, path, _):
    os.chmod(path, 0o700)
    func(path)


def setup_clone(name, full, login, uid, kit):
    clone = WORK / name
    if (clone / ".git").exists():
        _, url, _ = sh("git", "-C", str(clone), "remote", "get-url", "origin")
        if url.lower() != f"https://github.com/{full}.git".lower():
            shutil.rmtree(clone, onerror=_rm_ro)
    if not (clone / ".git").exists():
        clone.mkdir(parents=True, exist_ok=True)
        sh("git", "init", "-q", str(clone), check=True)
        sh("git", "-C", str(clone), "remote", "add", "origin", f"https://github.com/{full}.git", check=True)
    for k, v in (("user.name", login), ("user.email", f"{uid}+{login}@users.noreply.github.com"), ("core.autocrlf", "false"),
                 ("core.longpaths", "true"), ("gc.auto", "0")):
        sh("git", "-C", str(clone), "config", "--local", k, v, check=True)
    try:      # zip の展開で空のフォルダが失われていると、git が prep.git をリポと認めない（参照は packed-refs にある）
        (kit / "prep.git" / "refs" / "heads").mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    (clone / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
    # 改行は LF で書く（Windows の write_text は CR+LF にする。git は alternates の CR をパスの一部として読み、オブジェクトが見つからなくなる）
    (clone / ".git" / "objects" / "info" / "alternates").write_bytes(((kit / "prep.git" / "objects").as_posix() + "\n").encode("utf-8"))
    return clone


def verify_resume(clone, exp):
    """リポの main が、予行の記録の先頭からの並びと同じ中身であることを確かめる。→ 済んだ手順の数。"""
    code, ls, err = sh("git", "-C", str(clone), "ls-remote", "origin", "refs/heads/main")
    if code:
        raise RuntimeError(f"リポに接続できない：{err[:200]}")
    if not ls:
        return 0
    if sh("git", "-C", str(clone), "fetch", "-q", "origin", "main")[0]:
        raise RuntimeError("main を取得できない")
    _, out, _ = sh("git", "-C", str(clone), "rev-list", "--first-parent", "--reverse", "refs/remotes/origin/main")
    commits = out.split()
    if len(commits) > len(exp["steps"]):
        stop("リポの main に、予行の記録より多くのコミットがあります。")
    for c, step in zip(commits, exp["steps"]):
        _, tree, _ = sh("git", "-C", str(clone), "rev-parse", f"{c}^{{tree}}")
        if tree != step["tree"]:
            stop(f"リポの main が予行の記録と違います（{step['title']}）。このリポには積めません。")
    return len(commits)


def intro_done(clone, exp):
    """公開済みのリポで、main の先頭が正解表のとおり（導入まで）か。運用が始まって後にコミットが足されていてもよい。"""
    code, ls, err = sh("git", "-C", str(clone), "ls-remote", "origin", "refs/heads/main")
    if code:
        stop(f"リポに接続できません。しばらくしてから、もう一度起動してください：{err[:160]}")
    if not ls or sh("git", "-C", str(clone), "fetch", "-q", "origin", "main")[0]:
        stop("main を取得できません。しばらくしてから、もう一度起動してください。")
    _, out, _ = sh("git", "-C", str(clone), "rev-list", "--first-parent", "--reverse", "refs/remotes/origin/main")
    commits = out.split()
    if len(commits) < len(exp["steps"]):
        return False
    for c, step in zip(commits, exp["steps"]):
        _, tree, _ = sh("git", "-C", str(clone), "rev-parse", f"{c}^{{tree}}")
        if tree != step["tree"]:
            stop(f"リポの main が予行の記録と違います（{step['title']}）。準備の担当に連絡してください。")
    return True


def template_dir(kit):
    """導入の PR に使う雛形の写し。差し替えで後から入った版を使う（v3 の差し替えは city_template_snapshot_v3、v2 は _v2）。"""
    for name in ("city_template_snapshot_v3", "city_template_snapshot_v2"):
        if (kit / name).is_dir():
            return kit / name
    return kit / "city_template_snapshot"


def run_replay(kit, clone, full, exp):
    """積み上げる。一時的な失敗（通信・時間切れ・スリープ明け）で止まったら、つながるのを待って続きから自動でやり直す。
    中身の問題（予行と違う、名義、検査の不合格）と、同じところで進まない失敗が続いた場合だけ、人を呼ぶ。"""
    args = ["--prep", str(kit / "prep.git"), "--overlay", str(kit / "city_overlay"), "--city-template", str(template_dir(kit)),
            "--repo", str(clone), "--releases", str(kit / "releases.json"), "--github", full, "--expect", str(kit / "expected.json"),
            "--forbidden", str(HERE / "forbidden.local.txt")] + (["--until", exp["_until"]] if exp.get("_until") else [])
    stuck, last, trouble, shown = 0, -1, 0, None
    while True:
        wait_online()
        git_auth()
        rp = R.Replay(R.parser().parse_args(args))
        rp.say = lambda s, rp=rp: say(f"[{time.strftime('%H:%M')}・{(time.time() - rp.t0) / 60:5.1f} 分] {s}")
        try:
            rp.run()
            return
        except R.Fatal as e:
            stop(str(e))
        except KeyboardInterrupt:
            stop("中断しました。")
        except (R.Stop, Exception) as e:
            unexpected = not isinstance(e, R.Stop)
            if unexpected:      # 想定していない失敗（ファイルの操作の失敗、メモリ不足など）：記録に残し、一時的な失敗と同じ扱いでやり直す
                import traceback
                tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                say(f"  [{time.strftime('%H:%M')}] 想定していない失敗：\n{tb}")
                e = R.Stop(f"想定していない失敗（{type(e).__name__}）\n{tb[-1200:]}")
            try:
                done = verify_resume(clone, exp)
            except SystemExit:
                raise
            except Exception:
                done = last
            lines = [l.strip() for l in str(e).splitlines() if l.strip()]      # 1行めは失敗したコマンド、最後の行が理由であることが多い：両方を出す
            first = (lines[0][:200] + (f" ／ {lines[-1][:300]}" if len(lines) > 1 else "")) if lines else "（理由の表示なし）"
            full = "\n".join(l.rstrip() for l in str(e).strip().replace("\r\n", "\n").replace("\r", "\\r").split("\n") if l.strip())[:3000]      # 紛れ込んだ CR は \\r と見えるように出す
            if not unexpected and full != shown:      # 理由の全文は、最初に起きたときに出す（同じ理由のくり返しでは出さない）。待ち時間が終わるのを待たずに読める
                say(f"  [{time.strftime('%H:%M')}] 失敗の理由（全文）：\n" + "\n".join("      " + l for l in full.splitlines()))
                shown = full
            if not unexpected and R.server_trouble(e) and trouble < 150:      # GitHub の側の不調：こちらでは直せない。10 分おきに、最長で丸1日ほど待ち続ける
                trouble += 1
                say(f"  [{time.strftime('%H:%M')}] GitHub の側の不調のようです。10 分後に続きからやり直します（{done} 手順めまで済み）：{str(e).strip().splitlines()[-1][:160]}")
                if "http.version" not in GIT_EXTRA and re.search(r"HTTP/2|curl 92|curl 16", str(e)):      # HTTP/2 の通信が途中で切れる環境がある（検査をする中継など）
                    GIT_EXTRA["http.version"] = "HTTP/1.1"
                    say("    （HTTP/2 の通信の失敗のため、以後は HTTP/1.1 で通信します）")
                time.sleep(600)
                continue
            stuck = stuck + 1 if done == last else 1
            last = done
            if stuck >= 6:
                stop(f"同じところ（{done} 手順め）で {stuck} 回続けて進みませんでした。最後の理由：\n{str(e)[:1500]}")
            wait = min(60 * stuck, 600)
            say(f"  [{time.strftime('%H:%M')}] 一時的な失敗のため、{wait} 秒後に続きからやり直します（{done} 手順めまで済み、{stuck} 回め）：{first}")
            time.sleep(wait)


def stack(kit, name, full, login, uid, label):
    exp = load_kit(kit)
    empty = ensure_repo(full)
    clone = setup_clone(name, full, login, uid, kit)
    git_auth()
    tls_check(clone)
    try:
        done = 0 if empty else verify_resume(clone, exp)
    except RuntimeError as e:
        wait_online()
        done = verify_resume(clone, exp)
    if done >= len(exp["steps"]) and all(sh("gh", "release", "view", t, "--repo", full)[0] == 0 for t in exp["tags"]):
        ok(f"{label}：{full} は最後まで済んでいる")
        return
    say(f"  {label}：{full}　手順 {len(exp['steps'])}（済み {done}）、リリース {len(exp['tags'])}")
    run_replay(kit, clone, full, exp)
    ok(f"{label}：{full} の積み上げが済んだ")


# ---- 公開前の設定と点検（公開への切り替えと、その後の設定は人が画面で行う）----

REPO_SETTINGS = {"has_issues": True, "allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": False,
                 "allow_auto_merge": True, "delete_branch_on_merge": True, "allow_update_branch": False,
                 "pull_request_creation_policy": "collaborators_only"}      # プルリクエストを作れるのは共同作業者だけ（提案は Issue で届く）
# 各設定の、GitHub の画面での場所と言葉（公開の後に人が設定するとき、start_check が示す）
SETTING_UI = {
    "has_issues": "Settings → General → Features の「Issues」にチェック",
    "pull_request_creation_policy": "Settings → General → Features の「Pull requests」の選択肢で「Collaborators only」",
    "allow_merge_commit": "Settings → General → Pull Requests の「Allow merge commits」にチェック",
    "allow_squash_merge": "Settings → General → Pull Requests の「Allow squash merging」にチェック",
    "allow_rebase_merge": "Settings → General → Pull Requests の「Allow rebase merging」を外す",
    "allow_update_branch": "Settings → General → Pull Requests の「Always suggest updating pull request branches」を外す",
    "allow_auto_merge": "Settings → General → Pull Requests の「Allow auto-merge」にチェック",
    "delete_branch_on_merge": "Settings → General → Pull Requests の「Automatically delete head branches」にチェック",
    "var:CITYGML_STRICT_GATE": "Settings → Secrets and variables → Actions → Variables で、CITYGML_STRICT_GATE を 1 に",
}
# 非公開の間は設定できないとわかっている項目（無料プランの Organization。2026-12-01、自動マージがグレーアウトして判明）。公開の後に人が設定する
PUBLIC_ONLY = {"allow_auto_merge"}

LABELS = [("tooling", "5319e7", ".github/ の下を変えるプルリクエスト（区の担当者が付ける）"),
          ("texture-override", "d93f0b", "既存のテクスチャ画像を同じ名前で置き換える例外（区の担当者が付ける）"),
          ("identity-review", "0e8a16", "建物の同一性の結び付けの一括の提出（区の担当者が付ける）")]
VARIABLES = {"CITYGML_STRICT_GATE": "1"}


def gh_json(*args):
    code, out, err = sh("gh", "api", *args)
    if code:
        return None, err
    try:
        return (json.loads(out) if out else {}), ""
    except ValueError:
        return None, out[:200]



TEST_ID = 15368      # GitHub Actions のアプリの番号（必須の検査の出どころ）


def test_target(repo, ref, bldg_dir):
    """試験の PR に使う建物：小さい GML から順に、最初の「用途（bldg:usage）と建物 ID を持つ建物」を選ぶ（中身が同じなら、いつも同じ建物）。
    用途を、コードリストにない値 9999 にする（自動検査のうち code-list の行だけが不合格になる。高さを文字にすると、検査の一部がエラーで止まり、試験として紛らわしい）。
    → (ファイル名, 建物 ID, 元の値, 値を 9999 にした中身) か None"""
    _, out, _ = sh("git", "-C", str(repo), "ls-tree", "-l", f"{ref}:{bldg_dir}")
    files = []
    for line in out.splitlines():
        meta, name = line.split("\t", 1)
        if name.endswith(".gml"):
            files.append((int(meta.split()[3]), name))
    for _, name in sorted(files)[:50]:
        raw = subprocess.run(["git", "-C", str(repo), "show", f"{ref}:{bldg_dir}/{name}"], capture_output=True).stdout
        pos = 0
        while True:
            start = raw.find(b"<bldg:Building ", pos)
            if start < 0:
                break
            end = raw.find(b"</bldg:Building>", start)
            if end < 0:
                break
            part = raw[start:end]
            u = re.search(rb"<bldg:usage[^>]*>([^<]+)</bldg:usage>", part)
            idm = re.search(rb"<uro:buildingID>([^<]+)</uro:buildingID>", part)
            if u and idm and u.group(1) != b"9999":
                s, e = start + u.start(1), start + u.end(1)
                return name, idm.group(1).decode(), u.group(1).decode(), raw[:s] + b"9999" + raw[e:]
            pos = end + 1
    return None


def test_pr_url(full, texts, building, old):
    from urllib.parse import quote
    t = texts["test_pr"]
    body = t["body"].replace("{building}", building).replace("{old}", old)
    return f"https://github.com/{full}/compare/main...{t['branch']}?quick_pull=1&title={quote(t['title'])}&body={quote(body)}"


def push_test_branch(full, cfg, texts, avoid=None):
    """試験用のブランチ（建物 1 棟の用途を、コードリストにない値にしたコミット 1 つ）を置く。公開の後に、人がリンクから PR を作るだけで試験できるように。"""
    branch, data = texts["test_pr"]["branch"], cfg["data_dirs"][0]
    clone = WORK / "citygml"
    if sh("git", "-C", str(clone), "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")[0]:
        stop("試験用のブランチを作るために main を取得できません。")
    t = test_target(clone, "refs/remotes/origin/main", f"{data}/udx/bldg")
    if t is None:
        stop("試験に使える建物（用途と建物 ID を持つもの）が見つかりません。準備の担当に連絡してください。")
    name, bid, old, new = t
    url = test_pr_url(full, texts, bid, old)
    (WORK / "試験の建物.json").write_text(json.dumps({"building": bid, "old": old}, ensure_ascii=False) + "\n", encoding="utf-8")
    _, remote, _ = sh("git", "-C", str(clone), "ls-remote", "origin", f"refs/heads/{branch}")
    if remote:
        ok(f"試験用のブランチ {branch} は済み")
        return url
    blob = subprocess.run(["git", "-C", str(clone), "hash-object", "-w", "--stdin"], input=new, capture_output=True).stdout.decode().strip()
    idx = WORK / "test_index"
    idx.unlink(missing_ok=True)
    env = dict(os.environ, GIT_INDEX_FILE=str(idx))
    run = lambda *a: subprocess.run(["git", "-C", str(clone), *a], env=env, capture_output=True, text=True, check=True).stdout.strip()
    run("read-tree", "refs/remotes/origin/main")
    run("update-index", "--cacheinfo", f"100644,{blob},{data}/udx/bldg/{name}")
    tree = run("write-tree")
    idx.unlink(missing_ok=True)
    msg = f"{texts['test_pr']['title']}\n\nBuilding: {bid}"
    c = run("commit-tree", tree, "-p", "refs/remotes/origin/main", "-m", msg)
    if c == avoid:      # 作り直し：前と同じコミットにならないよう、作成の時刻を 1 秒ずらす（前の判定を拾わないため）
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{int(time.time()) + 1} +0900"
        c = run("commit-tree", tree, "-p", "refs/remotes/origin/main", "-m", msg)
    if sh("git", "-C", str(clone), "push", "-q", "origin", f"{c}:refs/heads/{branch}")[0]:
        stop(f"試験用のブランチ {branch} を置けません。")
    ok(f"試験用のブランチ {branch} を置いた（建物 {bid} の用途 {old} → 9999）")
    return url

def prepublic(full, cfg, texts, exp):
    """公開の前にできる設定（リポの設定・ラベル・変数）を行い、確かめられることを点検する。済んでいる設定は変えない（何度走らせてもよい）。
    公開への切り替えと公開の直後の設定は publish（v8）、試験は run_test_pr が行う。"""
    say("\n6. 公開の前の設定と点検")
    owner = full.split("/")[0]
    v, err = gh_json(f"repos/{full}")
    if v is None:
        stop(f"リポの設定を読めません：{err[:200]}")
    if v.get("visibility") != "private":
        stop(f"{full} は既に非公開ではありません（{v.get('visibility')}）。公開の前の設定は、非公開の間に行うものです。もう一度起動すると、公開の後の設定から続けます。")
    # (1) リポの設定（v8 の場面 5）。1項目ずつ試し、非公開の間に設定できない項目は止まらずに「公開の後に設定する項目」に回す
    deferred = []      # (設定の名前, 理由)
    done_now = []
    for k, want in REPO_SETTINGS.items():
        if v.get(k) == want:
            continue
        if k in PUBLIC_ONLY:
            deferred.append((k, "非公開の間は設定できない"))
            continue
        arg = ["-F", f"{k}={str(want).lower()}"] if isinstance(want, bool) else ["-f", f"{k}={want}"]
        code, _, err = sh("gh", "api", "-X", "PATCH", f"repos/{full}", *arg)
        got, _ = gh_json(f"repos/{full}")
        if code or (got or {}).get(k) != want:
            deferred.append((k, "非公開の間に設定できなかった" + (f"（{err[:120]}）" if code and err else "")))
        else:
            done_now.append(k)
    ok("リポの設定：" + ("済み" if not done_now else f"{len(done_now)} 項目を設定した") +
       (f"（公開の後に設定する項目 {len(deferred)}：{'、'.join(k for k, _ in deferred)}）" if deferred else ""))
    # (2) ラベル
    made = []
    for name, color, desc in LABELS:
        if sh("gh", "api", f"repos/{full}/labels/{name}")[0]:
            code, _, err = sh("gh", "api", "-X", "POST", f"repos/{full}/labels", "-f", f"name={name}", "-f", f"color={color}", "-f", f"description={desc}")
            if code:
                stop(f"ラベル {name} を作れません：{err[:200]}")
            made.append(name)
    ok(f"ラベル（{'、'.join(n for n, _, _ in LABELS)}）" + ("を作った：" + "、".join(made) if made else "は済み"))
    # (3) 変数（非公開の間に作れる）
    for name, value in VARIABLES.items():
        cur, _ = gh_json(f"repos/{full}/actions/variables/{name}")
        if cur is None:
            code, _, err = sh("gh", "api", "-X", "POST", f"repos/{full}/actions/variables", "-f", f"name={name}", "-f", f"value={value}")
        elif cur.get("value") != value:
            code, _, err = sh("gh", "api", "-X", "PATCH", f"repos/{full}/actions/variables/{name}", "-f", f"value={value}")
        else:
            ok(f"変数 {name}={value} は済み")
            continue
        if code:      # 非公開の間に作れなければ、公開の後に設定する項目に回す
            deferred.append((f"var:{name}", "非公開の間に設定できなかった" + (f"（{err[:120]}）" if err else "")))
            continue
        ok(f"変数 {name}={value} を設定した")
    if gh_json(f"repos/{full}/actions/variables/CITYGML_CI")[0] is not None:
        stop("変数 CITYGML_CI があります。自動検査が止まるので、Settings → Secrets and variables → Actions → Variables で消してから、もう一度起動してください。")

    # (4) Organization のプロフィールと、確認を求めるチーム（admin:org の権限で行う）
    prof = texts["org_profile"]
    org, _ = gh_json(f"orgs/{owner}")
    if org is None:
        stop(f"Organization {owner} の設定を読めません。")
    diff = {k: v for k, v in prof.items() if org.get(k) != v}
    if diff:
        args = []
        for k, v in diff.items():
            args += ["-f", f"{k}={v}"]
        code, _, err = sh("gh", "api", "-X", "PATCH", f"orgs/{owner}", *args)
        if code:
            stop(f"Organization のプロフィールを設定できません（Owner であること、ログインの権限 admin:org を確かめてください）：{err[:200]}")
        ok("Organization のプロフィール（表示名・説明・場所）を設定した")
    else:
        ok("Organization のプロフィールは済み")
    team, _ = gh_json(f"orgs/{owner}/teams/maintainers")
    if team is None:
        code, _, err = sh("gh", "api", "-X", "POST", f"orgs/{owner}/teams", "-f", "name=maintainers", "-f", "privacy=closed",
                          "-f", "description=台東区の建物3D都市モデルの確認を担当するチーム")
        if code:
            stop(f"チーム maintainers を作れません：{err[:200]}")
        ok("チーム maintainers を作った（Visible）")
    elif team.get("privacy") != "closed":
        if sh("gh", "api", "-X", "PATCH", f"orgs/{owner}/teams/maintainers", "-f", "privacy=closed")[0]:
            stop("チーム maintainers を Visible にできません。")
        ok("チーム maintainers を Visible にした")
    perm, _ = gh_json(f"orgs/{owner}/teams/maintainers/repos/{full}", "-H", "Accept: application/vnd.github.v3.repository+json")
    if not (perm or {}).get("permissions", {}).get("push"):
        code, _, err = sh("gh", "api", "-X", "PUT", f"orgs/{owner}/teams/maintainers/repos/{full}", "-f", "permission=push")
        if code:
            stop(f"チーム maintainers に {full} の Write の権限を与えられません：{err[:200]}")
        ok(f"チーム maintainers に {full} の Write の権限を与えた")
    else:
        ok("チーム maintainers の権限は済み")
    # (5) 試験用のブランチ（公開の後に、run_test_pr が PR を作る）
    url = push_test_branch(full, cfg, texts)
    (WORK / "試験のPRを作るリンク.txt").write_text(url + "\n", encoding="utf-8")

    # (6) 点検（記録のための一覧。人の設定はこのあと people_settings が画面を開いて案内する）
    rows, todo = [], []

    def row(good, text, fix=None):
        rows.append(("OK  " if good else "要対応 ") + text)
        if not good and fix:
            todo.append(fix)

    main_cfg, _ = gh_json(f"repos/{full}/contents/4dcitygml.json", "-H", "Accept: application/vnd.github.raw")
    want = {k: cfg[k] for k in ("tools", "min_hub", "proposal_reviewers")}
    row(main_cfg is not None and all(main_cfg.get(k) == x for k, x in want.items()),
        "main の 4dcitygml.json（" + "、".join(f"{k}={x}" for k, x in want.items()) + "）", "main の 4dcitygml.json が導入の内容と違います。準備の担当に連絡してください。")
    rel, _ = gh_json(f"repos/{full}/releases?per_page=100")
    tags = {r["tag_name"] for r in rel or []}
    row(set(exp["tags"]) <= tags, f"リリース {len(set(exp['tags']) & tags)}／{len(exp['tags'])}", "リリースが揃っていません。準備の担当に連絡してください。")
    prs, _ = gh_json(f"repos/{full}/pulls?state=closed&per_page=5&sort=updated&direction=desc")
    row(any(p["title"] == texts["intro_title"] and p.get("merged_at") for p in prs or []), f"導入のプルリクエスト（{texts['intro_title']}）がマージ済み")
    org, _ = gh_json(f"orgs/{owner}")
    row(all((org or {}).get(k) == v for k, v in prof.items()), "Organization のプロフィール（表示名・説明・場所）")
    tfa = (org or {}).get("two_factor_requirement_enabled")
    row(tfa is True, "Organization：2要素認証が必須" if tfa is not None else "Organization：2要素認証が必須か（読めませんでした）",
        "Organization の Settings → Authentication security で、2要素認証を必須にする（このあと案内します）")
    mdi = (org or {}).get("members_can_delete_issues")
    row(mdi is True, "Organization：管理者が Issue を消せる" + ("" if mdi is not None else "か（読めませんでした）"),
        "Organization の Member privileges で「Allow repository administrators to delete issues」を有効にする（このあと案内します）")
    team, _ = gh_json(f"orgs/{owner}/teams/maintainers")
    if team is None:
        row(False, "チーム maintainers がありません", "チーム maintainers を作り、citygml に Write の権限を与える（このあと案内します）")
    else:
        row(team.get("privacy") == "closed", "チーム maintainers が Visible", "チーム maintainers を Visible にする（このあと案内します）")
        perm, _ = gh_json(f"orgs/{owner}/teams/maintainers/repos/{full}", "-H", "Accept: application/vnd.github.v3.repository+json")
        p = (perm or {}).get("permissions", {})
        row(bool(p.get("push")), "チーム maintainers が citygml に Write 以上", "チーム maintainers に citygml の Write の権限を与える（このあと案内します）")
    collab, _ = gh_json(f"repos/{full}/collaborators?permission=push&per_page=100")
    n = len(collab or [])
    row(n >= 2, f"書き込める人 {n} 人（2 人以上）", "書き込める人を 2 人以上にする（提案者本人の OK は数えないため。このあと案内します）")
    for k, why in deferred:
        rows.append(f"公開後 {SETTING_UI[k]}（{why}。公開の直後にスクリプトが設定）")
    (WORK / "公開後に設定する項目.txt").write_text("".join(f"{SETTING_UI[k]}\n" for k, _ in deferred), encoding="utf-8")
    text = "公開の前の点検（" + time.strftime("%Y-%m-%d %H:%M") + "）\n" + "\n".join("  " + r for r in rows)
    if todo:
        text += "\n\n公開の前に、人が行うこと：\n" + "\n".join(f"  {i}. {t}" for i, t in enumerate(todo, 1))
    if deferred:
        text += "\n\n公開の直後に、スクリプトが設定する項目：\n" + "\n".join(f"  ・{SETTING_UI[k]}" for k, _ in deferred)
    say("\n" + text)
    (WORK / "公開前の点検.txt").write_text(text + "\n", encoding="utf-8")
    return todo


# ---- 自己診断（仮のデータ）----

def selftest(owner, login, uid, scopes):
    say("\n3. 自己診断（仮の小さなデータで、このコンピューターから GitHub への一連の操作を確かめる。5〜10 分）")
    mark = WORK / "selftest_ok.txt"
    if mark.exists():
        ok(f"自己診断は済み（{mark.read_text(encoding='utf-8').strip()}）")
        return
    namefile = WORK / "selftest_repo.txt"
    if namefile.exists():
        full = namefile.read_text(encoding="utf-8").strip()
    else:
        full = f"{owner}/citygml-selftest-{time.strftime('%Y%m%d%H%M')}"
        namefile.write_text(full, encoding="utf-8")
    stack(HERE / "selftest", "selftest", full, login, uid, "自己診断")
    removed = False
    if "delete_repo" in scopes and re.fullmatch(r"[A-Za-z0-9_.-]+/citygml-selftest-\d{12}", full):   # 自分で作った自己診断用のリポだけを消す
        code, _, err = sh("gh", "repo", "delete", full, "--yes")
        removed = code == 0
        if not removed:
            say(f"  自己診断用のリポを消せませんでした（後で画面から消してください）：{err[:200]}")
    mark.write_text(f"{time.strftime('%Y-%m-%d %H:%M')} {full}" + ("（削除済み）" if removed else "（未削除：GitHub の画面で消してください）"), encoding="utf-8")
    ok("自己診断に合格" + ("（自己診断用のリポは削除済み）" if removed else f"。自己診断用のリポ {full} は、後で GitHub の画面から消してください"))


# ---- 道具のリポ ----

def push_tools(full, login, uid, bad):
    say("\n5. 道具のリポ")
    for p in sorted((HERE / "tools_repo").rglob("*")):
        if p.is_file() and p.suffix in (".py", ".sh", ".json", ".md", ".cmd", ""):
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                if bad.search(line) and "GENERIC = [" not in line and "帰属行" not in line:
                    stop(f"道具のリポの中身に想定外の文字列：{p.name}")
    empty = ensure_repo(full, allow_public=True)
    clone = WORK / "tools-push"
    if clone.exists():
        shutil.rmtree(clone, onerror=_rm_ro)
    shutil.copytree(HERE / "tools_repo", clone)
    for c in (["init", "-q", "-b", "main"], ["config", "--local", "user.name", login], ["config", "--local", "user.email", f"{uid}+{login}@users.noreply.github.com"],
              ["config", "--local", "core.autocrlf", "false"], ["add", "-A"]):
        sh("git", "-C", str(clone), *c, check=True)
    _, tracked, _ = sh("git", "-C", str(clone), "ls-files", check=True)
    for f in tracked.splitlines():      # 実行の印は、どの OS で積んでも同じにする（Windows には実行の印がなく、そのままだと .sh の印が落ちる）
        sh("git", "-C", str(clone), "update-index", "--chmod=" + ("+x" if f.endswith(".sh") else "-x"), "--", f, check=True)
    sh("git", "-C", str(clone), "remote", "add", "origin", f"https://github.com/{full}.git", check=True)
    tls_check(clone)      # 道具のリポだけを設定するときも、証明書の確かめ方の切り替えを試す
    if empty:
        sh("git", "-C", str(clone), "commit", "-q", "-m", "最初のコミット：組み立て・履歴のスクリプトと、履歴を作った道具", check=True)
        sh("git", "-C", str(clone), "push", "-q", "origin", "main", check=True)
        ok(f"{full} に置いた")
        return
    # 既に中身がある：同じなら何もしない。違えば、今ある履歴の上に更新のコミットを1つ足す（履歴は書き換えない）
    sh("git", "-C", str(clone), "fetch", "-q", "origin", "main", check=True)
    _, tree, _ = sh("git", "-C", str(clone), "write-tree", check=True)
    _, rtree, _ = sh("git", "-C", str(clone), "rev-parse", "FETCH_HEAD^{tree}", check=True)
    if tree.strip() == rtree.strip():
        ok(f"{full} は、この一式の中身と同じ（置き直さない）")
        return
    _, parent, _ = sh("git", "-C", str(clone), "rev-parse", "FETCH_HEAD", check=True)
    _, c, _ = sh("git", "-C", str(clone), "commit-tree", tree.strip(), "-p", parent.strip(), "-m", "道具の更新：4dcitygml の導入に合わせた版", check=True)
    sh("git", "-C", str(clone), "update-ref", "refs/heads/main", c.strip(), check=True)
    sh("git", "-C", str(clone), "push", "-q", "origin", "main", check=True)
    ok(f"{full} を更新した（コミットを1つ追加）")


def check_public(full, tools, cfg, texts, left=()):
    """公開の後の確かめ（start_check.cmd・go.py --check）。設定は何も変えない（読み取るだけ）。結果を「結果_公開後.txt」に書く。"""
    say("\n公開の後の確かめ（何も変えません。読み取るだけです）")
    owner = full.split("/")[0]
    rows, todo = [], []

    def row(good, text, fix=None):
        rows.append(("OK  " if good else "要対応 ") + text)
        if not good and fix:
            todo.append(fix)

    for name in (full, tools):
        v, _ = gh_json(f"repos/{name}")
        row((v or {}).get("visibility") == "public", f"{name} が公開", "もう一度起動する（公開の手順から続けます）")
    v, _ = gh_json(f"repos/{full}")
    off = [k for k, want in REPO_SETTINGS.items() if (v or {}).get(k) != want]
    row(not off, "リポの設定（Issues、プルリクエストの作成は共同作業者だけ、マージの方法、自動マージ、ブランチの更新の提案は無効、マージ後にブランチを消す）")
    for k in off:
        todo.append(f"{SETTING_UI[k]}（もう一度起動すると設定します）")
    ap, _ = gh_json(f"repos/{full}/actions/permissions")
    row(bool((ap or {}).get("enabled")), "Actions が有効", "もう一度起動する（Actions を有効にします）")
    fk, _ = gh_json(f"repos/{full}/actions/permissions/fork-pr-contributor-approval")
    if fk is None:
        rows.append("確認  外部の人のフォークからの PR の承認の設定は、読み取れませんでした（Settings → Actions → General で確かめられます）")
    else:
        row(fk.get("approval_policy") == "all_external_contributors", "外部の人のフォークからの PR は、すべて承認が要る", "もう一度起動する（承認の設定をします）")
    var, _ = gh_json(f"repos/{full}/actions/variables/CITYGML_STRICT_GATE")
    row((var or {}).get("value") == "1", "変数 CITYGML_STRICT_GATE=1", "もう一度起動する（変数を設定します）")
    row(gh_json(f"repos/{full}/actions/variables/CITYGML_CI")[0] is None, "変数 CITYGML_CI がない", "変数 CITYGML_CI を消す")
    good = rules_ok(full)
    row(good, "main のブランチの規則（削除・強制 push の禁止、PR が必須、承認 0、Code Owners なし、会話の解決、必須の検査 analyze・ci-report（GitHub Actions）、最新化は求めない）",
        "すぐにもう一度起動する（ブランチの規則を作ります）")
    # 試験の PR
    branch = texts["test_pr"]["branch"]
    prs, _ = gh_json(f"repos/{full}/pulls?state=all&head={owner}:{branch}")
    numfile = WORK / "試験のPR番号.txt"      # 閉じてブランチを消した後は、ブランチ名では見つからないことがあるので、番号を控えておく
    if prs:
        if not numfile.exists():      # 控えが無いときだけ（控えは、最後に作った試験の PR を指す）
            numfile.write_text(str(max(x.get("number", 0) for x in prs)) + "\n", encoding="utf-8")
    elif numfile.exists():
        one, _ = gh_json(f"repos/{full}/pulls/{numfile.read_text(encoding='utf-8').strip()}")
        prs = [one] if one else []
    link = (WORK / "試験のPRを作るリンク.txt").read_text(encoding="utf-8").strip() if (WORK / "試験のPRを作るリンク.txt").exists() else ""
    if not prs:
        row(False, "試験の PR がまだありません", "もう一度起動する（試験の PR を作って確かめます）")
    else:
        saved = numfile.read_text(encoding="utf-8").strip() if numfile.exists() else ""
        mine = [x for x in prs if str(x.get("number")) == saved]      # 控えた番号（最後に作った試験の PR）を最優先、無ければいちばん新しいもの
        p = mine[0] if mine else max(prs, key=lambda x: x.get("number", 0))
        d, _ = gh_json(f"repos/{full}/pulls/{p['number']}")
        cr, _ = gh_json(f"repos/{full}/commits/{p['head']['sha']}/check-runs?check_name=analyze")
        an = [c for c in (cr or {}).get("check_runs", []) if c.get("name") == "analyze"]
        concl = an[0].get("conclusion") if an else None
        rows.append(f"記録  試験の PR：{p['html_url']}")
        if an:
            rows.append(f"記録  analyze の実行：{an[0].get('html_url')}")
        if concl is None:
            row(False, "試験の PR の analyze がまだ終わっていません", "数分待ってから、もう一度起動する")
        else:
            row(concl == "failure", f"試験の PR の analyze が不合格（{concl}）",
                "不正な値なのに analyze が不合格になりません。運用を始めず、準備の担当に連絡してください")
            if p["state"] == "open":
                row((d or {}).get("mergeable_state") == "blocked", f"試験の PR はマージできない（{(d or {}).get('mergeable_state')}）",
                    "検査が不合格なのにマージできる状態です。運用を始めず、準備の担当に連絡してください")
                todo.append("もう一度起動する（試験の PR を閉じ、ブランチを消します）")
            else:
                row(not p.get("merged_at"), "試験の PR は、マージせずに閉じてある", "試験の PR がマージされています。準備の担当に連絡してください")
                br = sh("gh", "api", f"repos/{full}/branches/{branch}")[0] == 0
                if br:
                    todo.append("もう一度起動する（試験用のブランチを消します）")
    org, _ = gh_json(f"orgs/{owner}")
    row(all((org or {}).get(k) == v for k, v in texts["org_profile"].items()), "Organization のプロフィール", "もう一度起動する（プロフィールを入れます）")
    row((org or {}).get("two_factor_requirement_enabled") is True, "Organization：2要素認証が必須", None if left else "もう一度起動する（2要素認証の画面を開きます）")
    row((org or {}).get("members_can_delete_issues") is True, "Organization：管理者が Issue を消せる", None if left else "もう一度起動する（Issue の削除の許可の画面を開きます）")
    text = f"公開の後の確かめ（{time.strftime('%Y-%m-%d %H:%M')}）\n" + "\n".join("  " + r for r in rows)
    if link and not prs:
        text += f"\n\n試験の PR を作るリンク：\n  {link}"
    text += ("\n\n人が行うこと：\n" + "\n".join(f"  {i}. {t}" for i, t in enumerate(todo, 1))) if todo else ("\n\nすべて済んでいます。このファイルを準備の担当に渡してください。" if not left else
                                                                                      "\n\n公開と運用の開始に必要なことは済んでいます。このファイルを準備の担当に渡してください。")
    if left:
        text += "\n\n設定残（後でもう一度起動すると、ここから設定できます）：\n" + "\n".join(f"  ・{x}" for x in left)
    say("\n" + text)
    out = WORK / "結果_公開後.txt"
    out.write_text(text + "\n", encoding="utf-8")
    say(f"\n記録：{out}")


# ---- 対話（v8：ターミナルだけで、公開と運用の開始まで進める。設計 docs/設計_v8_ターミナル対話.md）----

POLL = 20                 # 試験の判定を待つ間隔（秒）
WAIT_LIMIT = 30 * 60      # 試験の判定を待つ上限（秒）


def read(prompt="> "):
    return input(prompt).strip()


def open_url(url):
    try:
        import webbrowser
        return webbrowser.open(url)
    except Exception:
        return False


def quit_here():
    say("\n中断しました。もう一度起動すると、ここから続けます。")
    autostart(False)
    sys.exit(0)


def human_step(title, lines, url, verify, optional=False):
    """人に GitHub の画面で操作してもらう。Enter で画面を開き、済んだら Enter で確かめる。→ 済めば True、後回しなら False。"""
    good, _ = verify()
    if good:
        ok(f"{title}：済み")
        return True
    say(f"\n{title}")
    for line in lines:
        say("  " + line)
    say(f"  {url}")
    opened = False
    while True:
        say("  " + ("Enter：画面を開く" if not opened else "済んだら Enter：確かめる") + ("、s：後回し" if optional else "") + "、q：中断")
        v = read().lower()
        if v == "q":
            quit_here()
        if v == "s" and optional:
            say("  後回しにしました（公開の後でも設定できます）。")
            return False
        if not opened:
            if not open_url(url):
                say("  ブラウザを開けませんでした。上の URL を開いてください。")
            opened = True
            continue
        good, why = verify()
        if good:
            ok(f"{title}：確かめました")
            return True
        say(f"  まだ確かめられません：{why}")


def _org_flag(owner, key, why):
    org, _ = gh_json(f"orgs/{owner}")
    return (org or {}).get(key) is True, why


def site_url(owner, again=False):
    """プロフィールの URL（区の公式サイトのページ）。→ 済めば True、後回しなら False。"""
    org, _ = gh_json(f"orgs/{owner}")
    if (org or {}).get("blog"):
        ok("プロフィールの URL：済み")
        return True
    say(("\n" if not again else "\n（もう一度）") + "区の公式サイトで、このリポジトリを案内するページの URL があれば入力してください（後回しは Enter、中断は q）。")
    while True:
        v = read()
        if v.lower() == "q":
            quit_here()
        if not v:
            say("  後回しにしました。")
            return False
        if not re.match(r"https?://\S+$", v):
            say("  URL ではないようです（https:// で始まるもの）。もう一度入力してください（後回しは Enter）。")
            continue
        code, _, err = sh("gh", "api", "-X", "PATCH", f"orgs/{owner}", "-f", f"blog={v}")
        if code or (gh_json(f"orgs/{owner}")[0] or {}).get("blog") != v:
            say(f"  入れられませんでした（後回しにします）：{err[:120]}")
            return False
        ok("プロフィールの URL を入れました")
        return True


def item_two_factor(owner):
    return human_step("2要素認証", ["Organization の全員に、2要素認証を必須にします。",
                                     "「Require two-factor authentication」にチェックを入れて保存してください。"],
                      f"https://github.com/organizations/{owner}/settings/security",
                      lambda: _org_flag(owner, "two_factor_requirement_enabled", "まだ必須になっていません"), optional=True)


def item_delete_issues(owner):
    return human_step("Issue の削除の許可", ["悪意のある提案を消せるようにします。",
                                             "「Allow repository administrators to delete issues」にチェックを入れて保存してください。"],
                      f"https://github.com/organizations/{owner}/settings/member_privileges",
                      lambda: _org_flag(owner, "members_can_delete_issues", "まだ有効になっていません"), optional=True)


def item_second_person(full, owner):
    """書き込める人を 2 人以上に（2 人目は名前を聞いて招待）。招待済み（承認待ち）も済みとして扱う。→ 済めば True。"""
    collab, _ = gh_json(f"repos/{full}/collaborators?permission=push&per_page=100")
    if len(collab or []) >= 2:
        ok("書き込める人：2 人以上（済み）")
        return True
    inv, _ = gh_json(f"orgs/{owner}/teams/maintainers/invitations")
    if inv:
        ok("2 人目の担当者：招待済み（承認待ち：" + "、".join(i.get("login") or "?" for i in inv) + "）")
        return True
    say("\n2 人目の担当者")
    say("  提案者本人の OK は数えないため、書き込める人を 2 人以上にします。")
    say("  2 人目の担当者の GitHub のユーザー名を入力してください（後回しは Enter、中断は q）。招待はスクリプトが送ります。")
    while True:
        u = read()
        if u.lower() == "q":
            quit_here()
        if not u:
            say("  後回しにしました。")
            return False
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", u) or gh_json(f"users/{u}")[0] is None:
            say("  そのユーザー名は見つかりません。もう一度入力してください（後回しは Enter）。")
            continue
        code, _, err = sh("gh", "api", "-X", "PUT", f"orgs/{owner}/teams/maintainers/memberships/{u}", "-f", "role=member")
        if code:
            say(f"  招待を送れませんでした（後回しにします）：{err[:120]}")
            return False
        ok(f"{u} さんを maintainers に招待しました。GitHub から届くメールで、本人が承認してください。")
        return True


def readme_optional(full):
    say(f"\nREADME の確認（任意）  Enter：ブラウザで開く、s：見ない、q：中断\n  https://github.com/{full}")
    v = read().lower()
    if v == "q":
        quit_here()
    if v != "s":
        open_url(f"https://github.com/{full}")
        say("  開きました。読みながら先へ進めて構いません。")


def decide_public(full, tools, pending):
    say("\n公開")
    say("  公開の前の設定は済みました。" + ("" if not pending else "まだのもの（公開の後でも設定できます）：" + "、".join(pending)))
    say(f"  このあと、{full} を公開し、続けて規則・自動マージ・Actions を設定し、{tools} も公開します（数分）。")
    say(f"  公開してよければ、データのリポの名前（{full}）を入力してください（中断は q）。")
    if read() != full:
        say("  公開しませんでした（公開の前の設定は、そのままです）。もう一度起動すると、ここから続けます。")
        autostart(False)
        sys.exit(0)


def rules_ok(full):
    """main のブランチの規則が、ruleset_main.json のとおりか（rules/branches/main を読む）。"""
    rules, _ = gh_json(f"repos/{full}/rules/branches/main")
    by = {}
    for r in rules or []:
        by.setdefault(r["type"], []).append(r.get("parameters") or {})
    pr = (by.get("pull_request") or [{}])[0]
    checks = {(c.get("context"), c.get("integration_id")) for p in by.get("required_status_checks", []) for c in p.get("required_status_checks", [])}
    strict = any(p.get("strict_required_status_checks_policy") for p in by.get("required_status_checks", []))
    return ("deletion" in by and "non_fast_forward" in by and "pull_request" in by and pr.get("required_approving_review_count") == 0
            and not pr.get("require_code_owner_review") and bool(pr.get("required_review_thread_resolution"))
            and {("analyze", TEST_ID), ("ci-report", TEST_ID)} <= checks and not strict)


def ensure_ruleset(full):
    if rules_ok(full):
        ok("ブランチの規則：済み")
        return
    body = HERE / "ruleset_main.json"
    if not body.is_file():
        stop("一式に ruleset_main.json がありません。差し替えの zip を、もう一度上書きしてください。")
    existing = [r for r in (gh_json(f"repos/{full}/rulesets")[0] or []) if r.get("name") == "main"]
    if existing:
        code, _, err = sh("gh", "api", "-X", "PUT", f"repos/{full}/rulesets/{existing[0]['id']}", "--input", str(body))
    else:
        code, _, err = sh("gh", "api", "-X", "POST", f"repos/{full}/rulesets", "--input", str(body))
    if code or not rules_ok(full):
        stop(f"ブランチの規則を作れませんでした。すぐにもう一度起動してください（規則から続けます）。{err[:160]}")
    ok("ブランチの規則を作りました（main：PR が必須、検査 analyze・ci-report）")


def publish(full, tools, texts):
    """公開と、公開の直後の設定。規則を最初に作る（公開から規則ができるまでの無防備な時間を最短にする）。"""
    say("\n公開と、公開の直後の設定")
    v, _ = gh_json(f"repos/{full}")
    if (v or {}).get("visibility") != "public":
        code, _, err = sh("gh", "api", "-X", "PATCH", f"repos/{full}", "-f", "visibility=public")
        if code or (gh_json(f"repos/{full}")[0] or {}).get("visibility") != "public":
            stop(f"{full} を公開できませんでした：{err[:160]}")
        ok(f"{full} を公開しました")
    ensure_ruleset(full)
    owner = full.split("/")[0]
    prof = texts["org_profile"]
    org, _ = gh_json(f"orgs/{owner}")
    diff = {k: x for k, x in prof.items() if (org or {}).get(k) != x}
    if diff:
        args = []
        for k, x in diff.items():
            args += ["-f", f"{k}={x}"]
        sh("gh", "api", "-X", "PATCH", f"orgs/{owner}", *args)
        org, _ = gh_json(f"orgs/{owner}")
        if any((org or {}).get(k) != x for k, x in prof.items()):
            stop("Organization のプロフィールを入れられませんでした。もう一度起動してください。")
        ok("Organization のプロフィールを入れました")
    v, _ = gh_json(f"repos/{full}")
    for k, want in REPO_SETTINGS.items():      # 公開の前に設定できなかった項目（自動マージなど）
        if (v or {}).get(k) == want:
            continue
        arg = ["-F", f"{k}={str(want).lower()}"] if isinstance(want, bool) else ["-f", f"{k}={want}"]
        sh("gh", "api", "-X", "PATCH", f"repos/{full}", *arg)
        if (gh_json(f"repos/{full}")[0] or {}).get(k) != want:
            stop(f"公開の後も設定できませんでした：{SETTING_UI[k]}")
        ok(f"設定しました：{SETTING_UI[k]}")
    for name, value in VARIABLES.items():
        cur, _ = gh_json(f"repos/{full}/actions/variables/{name}")
        if (cur or {}).get("value") == value:
            continue
        if cur is None:
            sh("gh", "api", "-X", "POST", f"repos/{full}/actions/variables", "-f", f"name={name}", "-f", f"value={value}")
        else:
            sh("gh", "api", "-X", "PATCH", f"repos/{full}/actions/variables/{name}", "-f", f"value={value}")
        if (gh_json(f"repos/{full}/actions/variables/{name}")[0] or {}).get("value") != value:
            stop(f"変数 {name} を設定できませんでした。")
        ok(f"変数 {name}={value} を設定しました")
    ap, _ = gh_json(f"repos/{full}/actions/permissions")
    if not ((ap or {}).get("enabled") and ap.get("allowed_actions") == "all"):
        sh("gh", "api", "-X", "PUT", f"repos/{full}/actions/permissions", "-F", "enabled=true", "-f", "allowed_actions=all")
        ap, _ = gh_json(f"repos/{full}/actions/permissions")
        if not ((ap or {}).get("enabled") and ap.get("allowed_actions") == "all"):
            stop("Actions を有効にできませんでした。Organization の Settings → Actions → General の Policies で、"
                 "リポジトリが「Allow all actions and reusable workflows」を選べるようにしてから、もう一度起動してください。")
        ok("Actions を有効にしました")
    fk, err = gh_json(f"repos/{full}/actions/permissions/fork-pr-contributor-approval")
    if fk is None and not ("404" in err or "Not Found" in err):
        stop(f"フォークからの PR の承認の設定を読めませんでした。もう一度起動してください：{err[:160]}")
    if fk is not None and fk.get("approval_policy") != "all_external_contributors":
        sh("gh", "api", "-X", "PUT", f"repos/{full}/actions/permissions/fork-pr-contributor-approval", "-f", "approval_policy=all_external_contributors")
        if (gh_json(f"repos/{full}/actions/permissions/fork-pr-contributor-approval")[0] or {}).get("approval_policy") != "all_external_contributors":
            stop("外部の人のフォークからの PR に承認を求める設定ができませんでした。")
        ok("外部の人のフォークからの PR は、すべて承認が要るようにしました")
    v, _ = gh_json(f"repos/{tools}")
    if (v or {}).get("visibility") != "public":
        code, _, err = sh("gh", "api", "-X", "PATCH", f"repos/{tools}", "-f", "visibility=public")
        if code or (gh_json(f"repos/{tools}")[0] or {}).get("visibility") != "public":
            stop(f"{tools} を公開できませんでした：{err[:160]}")
        ok(f"{tools} を公開しました")


def exists(path):
    """GitHub の上にあるか。→ True／False。通信などのエラーは「無い」と取り違えずに止める。"""
    code, _, err = sh("gh", "api", path)
    if code == 0:
        return True
    if "404" in err or "Not Found" in err:
        return False
    stop(f"GitHub に問い合わせられませんでした（{path}）。しばらくしてから、もう一度起動してください：{err[:160]}")


def run_test_pr(full, cfg, texts):
    """試験：不合格の変更がマージできないことを、PR を作って確かめ、閉じて後片付けまでする。
    判定の前に閉じられた PR は使わずに作り直す（ブランチが無ければ置き直す）。"""
    say("\n試験（不合格の変更がマージできないこと）")
    owner, branch = full.split("/")[0], texts["test_pr"]["branch"]
    result, numfile = WORK / "試験の結果.txt", WORK / "試験のPR番号.txt"

    def find_pr():
        prs, _ = gh_json(f"repos/{full}/pulls?state=all&head={owner}:{branch}")
        prs = prs or []
        if not prs and numfile.exists():
            one, _ = gh_json(f"repos/{full}/pulls/{numfile.read_text(encoding='utf-8').strip()}")
            prs = [one] if one else []
        opened = [p for p in prs if p.get("state") == "open"]
        return opened[0] if opened else (prs[0] if prs else None)

    def clean_up(pr):
        if pr and pr.get("state") == "open":
            if sh("gh", "api", "-X", "PATCH", f"repos/{full}/pulls/{pr['number']}", "-f", "state=closed")[0]:
                stop("試験の PR を閉じられませんでした。もう一度起動してください。")
            ok("試験の PR を閉じました（マージはしていません）")
        if exists(f"repos/{full}/branches/{branch}"):
            if sh("gh", "api", "-X", "DELETE", f"repos/{full}/git/refs/heads/{branch}")[0]:
                stop(f"試験用のブランチ {branch} を消せませんでした。もう一度起動してください。")
            ok(f"試験用のブランチ {branch} を消しました")

    def analyze_of(sha):
        cr, _ = gh_json(f"repos/{full}/commits/{sha}/check-runs?check_name=analyze")
        an = [c for c in (cr or {}).get("check_runs", []) if c.get("name") == "analyze"]
        return an[0] if an else None

    if result.exists():      # 判定は済み：後片付けだけ
        clean_up(find_pr())
        ok("試験：済み")
        return
    pr, old_sha = find_pr(), None
    if pr and pr.get("state") != "open":
        an = analyze_of(pr["head"]["sha"])
        if pr.get("merged_at"):
            stop(f"試験の PR がマージされています。運用を始めず、準備の担当に連絡してください：{pr['html_url']}")
        if an and an.get("status") == "completed" and an.get("conclusion") == "failure" and rules_ok(full):
            # 前に済んだ試験（記録だけが無い。別のコンピューターで起動した等）：やり直さずに、済んだものとして記録する
            result.write_text(f"試験の PR：{pr['html_url']}（前に済んだもの）\nanalyze：{an.get('html_url')}（不合格）\n"
                              "マージ：できない（規則が analyze を必須とし、analyze が不合格）\n", encoding="utf-8")
            numfile.write_text(str(pr["number"]) + "\n", encoding="utf-8")
            clean_up(pr)
            ok("試験：済み（前に済んだ試験の結果を記録しました）")
            return
        say("  前の試験の PR は、判定の前に閉じられていました。新しいコミットで作り直します。")
        old_sha = pr["head"]["sha"]
        pr = None
        numfile.unlink(missing_ok=True)
        if exists(f"repos/{full}/branches/{branch}"):      # 古いコミットのままだと、前の判定（取り消し）を拾うことがある
            if sh("gh", "api", "-X", "DELETE", f"repos/{full}/git/refs/heads/{branch}")[0]:
                stop(f"試験用のブランチ {branch} を作り直せませんでした。もう一度起動してください。")
    if pr is None:
        if not exists(f"repos/{full}/branches/{branch}"):
            push_test_branch(full, cfg, texts, avoid=old_sha)
        info = json.loads((WORK / "試験の建物.json").read_text(encoding="utf-8")) if (WORK / "試験の建物.json").exists() else {"building": "-", "old": "-"}
        body = texts["test_pr"]["body"].replace("{building}", info["building"]).replace("{old}", info["old"])
        out = sh("gh", "api", "-X", "POST", f"repos/{full}/pulls", "-f", f"title={texts['test_pr']['title']}", "-f", f"body={body}",
                 "-f", f"head={branch}", "-f", "base=main")
        if out[0]:
            stop(f"試験の PR を作れませんでした。もう一度起動してください：{out[2][:160]}")
        pr = json.loads(out[1])
        ok(f"試験の PR を作りました：{pr['html_url']}")
    numfile.write_text(str(pr["number"]) + "\n", encoding="utf-8")
    def redo(why):      # 使える判定が無い試験の PR：閉じて消し、次の起動で新しいコミットから作り直す
        clean_up(pr)
        numfile.unlink(missing_ok=True)
        stop(f"{why}もう一度起動すると、試験を作り直します。")

    t0, shown = time.monotonic(), -1
    while True:
        an1 = analyze_of(pr["head"]["sha"])
        an = [an1] if an1 else []
        if an and an[0].get("status") == "completed":
            break
        waited = int(time.monotonic() - t0)
        if waited > WAIT_LIMIT:
            if not an:
                redo("試験の PR に、自動検査（analyze）が 30 分たっても始まりませんでした。")
            stop("自動検査（analyze）が 30 分たっても終わりません。しばらくしてから、もう一度起動してください（待ちの続きから始めます）。")
        if waited // 60 != shown:
            shown = waited // 60
            say(f"  自動検査（analyze）の結果を待っています（{shown} 分）…")
        time.sleep(POLL)
    concl = an[0].get("conclusion")
    if concl not in ("failure", "success"):      # 取り消し・時間切れなど：判定になっていない
        redo(f"自動検査（analyze）が判定に至りませんでした（{concl}）。")
    if concl != "failure":
        stop(f"不正な値なのに、自動検査が不合格になりません（{concl}）。運用を始めず、準備の担当に連絡してください。試験の PR は残してあります：{pr['html_url']}")
    state = None
    for _ in range(12):      # GitHub がマージできるかを決めるまで、少し時間がかかることがある
        state = (gh_json(f"repos/{full}/pulls/{pr['number']}")[0] or {}).get("mergeable_state")
        if state not in (None, "unknown"):
            break
        time.sleep(POLL)
    if state in ("dirty", "behind"):      # main と食い違った：閉じて消し、次の起動で作り直す
        clean_up(pr)
        stop("試験の PR が main と食い違いました（自動検査は不合格でした）。もう一度起動すると、規則を確かめて試験を終えます。")
    if state in (None, "unknown"):
        stop("GitHub が、試験の PR をマージできるかどうかをまだ決めていません。しばらくしてから、もう一度起動してください（試験の続きから始めます）。")
    if state != "blocked":
        stop(f"検査が不合格なのに、マージできる状態です（{state}）。運用を始めず、準備の担当に連絡してください。試験の PR は残してあります：{pr['html_url']}")
    if not rules_ok(full):      # 「マージできない」のが、analyze を必須とする規則によることを確かめる
        stop(f"main の規則が analyze を必須としていません。運用を始めず、準備の担当に連絡してください。試験の PR は残してあります：{pr['html_url']}")
    result.write_text(f"試験の PR：{pr['html_url']}\nanalyze：{an[0].get('html_url')}（不合格）\n"
                      f"マージ：できない（{state}。規則が analyze を必須とし、analyze が不合格）\n", encoding="utf-8")
    ok("試験の結果：自動検査は不合格、マージはできない（意図どおり）")
    clean_up(pr)


def pages_optional(full):
    """建物の履歴のページ（任意）。→ 済めば True、入れないなら False。"""
    if gh_json(f"repos/{full}/pages")[0] is not None:
        ok("建物の履歴のページ：済み")
        return True
    say("\n建物の履歴のページ（任意。建物 ID ごとの変更の履歴を見るページを公開します）  y：入れる、Enter：入れない、q：中断")
    v = read().lower()
    if v == "q":
        quit_here()
    if v != "y":
        say("  入れませんでした（後でも入れられます）。")
        return False
    code, _, err = sh("gh", "api", "-X", "POST", f"repos/{full}/pages", "-f", "build_type=workflow")
    if code:
        say(f"  入れられませんでした（後でも入れられます）：{err[:120]}")
        return False
    if sh("gh", "api", "-X", "POST", f"repos/{full}/actions/workflows/history-index.yml/dispatches", "-f", "ref=main")[0]:
        say("  ページの設定はしましたが、作成を始められませんでした（Actions の「Building history index (Pages)」を実行すると作られます）。")
    else:
        ok("建物の履歴のページを入れました（できあがるまで数分かかります）")
    return True


def publish_flow(full, tools, cfg, texts):
    """公開の前の人の設定 → 公開の判断 → 公開と直後の設定 → 試験 → 残りの設定 → 完了。何度起動しても、済んだところは飛ばす。
    人の設定は後回しにできる。公開に効く設定は公開の直前にもう一度、残ったものは最後にもう一度聞き、それでも残れば「設定残」として示して終わる。"""
    owner = full.split("/")[0]
    v, err = gh_json(f"repos/{full}")
    if v is None:
        stop(f"{full} の状態を読めませんでした。しばらくしてから、もう一度起動してください：{err[:160]}")
    public = v.get("visibility") == "public"
    if public:
        ensure_ruleset(full)      # 人に聞く前に（公開の直後に止まった場合、規則のない時間を延ばさない）
    names = {"two_factor": "2要素認証を必須にする", "delete_issues": "管理者が Issue を消せるようにする",
             "second": "2 人目の担当者を加える", "site": "プロフィールに区の公式サイトの URL を入れる"}
    items = {"two_factor": lambda: item_two_factor(owner), "delete_issues": lambda: item_delete_issues(owner),
             "second": lambda: item_second_person(full, owner), "site": lambda: site_url(owner, again=True)}
    at_public = ("two_factor", "delete_issues", "second")      # 公開した時点から効く設定
    say("\n人が行う設定（済んでいるものは飛ばします。後回しにもできます）")
    left = [k for k in at_public if not items[k]()]
    if not site_url(owner):
        left.append("site")
    if not public:
        readme_optional(full)
        again = [k for k in left if k in at_public]
        if again:
            say("\n公開の前に、もう一度：まだの設定があります（公開した時点から効く設定です。後回しにもできます）")
            left = [k for k in left if k not in again] + [k for k in again if not items[k]()]
        decide_public(full, tools, [names[k] for k in left])
    publish(full, tools, texts)
    run_test_pr(full, cfg, texts)
    pages_done = pages_optional(full)
    if left:      # 完走した後に、残りをもう一度だけ
        say("\n最後に、まだの設定をもう一度（後回しにもできます。後で起動し直しても設定できます）")
        left = [k for k in left if not items[k]()]
    say("\n完了")
    check_public(full, tools, cfg, texts, left=[names[k] for k in left] + ([] if pages_done else ["（任意）建物の履歴のページ"]))


def summary(full, tools, t0):
    text = f"""
完了しました（{time.strftime('%Y-%m-%d %H:%M')}、{(time.time() - t0) / 3600:.1f} 時間）。

  データのリポ：https://github.com/{full}（非公開。最初のコミットから、各年度のリリース、4dcitygml の導入まで）
  道具のリポ：  https://github.com/{tools}（非公開）

どちらも非公開のままです。
このあと行うこと（今回の作業の外）：{NEXT}
記録：{LOG}
"""
    say(text)
    (WORK / "結果.txt").write_text(text, encoding="utf-8")


def main():
    global LOG
    WORK.mkdir(exist_ok=True)
    LOG = WORK / f"log_{time.strftime('%Y%m%d_%H%M%S')}.txt"
    say("区の公式リポへの積み上げ（最初のコミットから、各年度のリリースまで）")
    want_delete = "--no-delete" not in sys.argv
    login, uid, scopes, bad = preflight(want_delete, org="--tools-only" not in sys.argv)      # --check（start_check.cmd）も、いまは start.cmd と同じ動き
    cfg = json.loads((HERE / "city_overlay" / "4dcitygml.json").read_text(encoding="utf-8"))
    texts = json.loads((HERE / "city_overlay" / "pr_texts.json").read_text(encoding="utf-8"))
    full, tools = cfg["repo"], texts["tools_repo"]
    owner = full.split("/")[0]
    if "--tools-only" in sys.argv:      # 道具のリポだけを設定する（データのリポには触れない）
        say(f"\n道具のリポ（{tools}）だけを設定します。無ければ空の非公開リポとして作り、中身が違えば更新のコミットを1つ足します。\n  GitHub のアカウント：{login}")
        ask(f"よければ、道具のリポの名前（{tools}）を入力してください。", expect=tools)
        git_auth()
        push_tools(tools, login, uid, bad)
        say(f"\n完了しました：https://github.com/{tools}（非公開のままです）")
        return
    exp = load_kit(HERE)
    global NEXT
    NEXT = "画面での確認、4dcitygml の導入、公開への切り替えと、その後の設定。"
    info, err = repo_info(full)
    if info is None and "Could not resolve" not in err:
        stop(f"{full} の状態を読めませんでした。しばらくしてから、もう一度起動してください：{err[:160]}")
    public = bool(info) and not info["isPrivate"]

    say("\n2. 確認")
    say(f"  GitHub のアカウント：{login}\n  データのリポ：{full}\n  道具のリポ：  {tools}\n  （無ければ、空の非公開リポとして作ります）\n"
        f"  手順 {len(exp['steps'])}、リリース {len(exp['tags'])}。" + ("公開済みなので、公開の後の設定と試験から続けます。" if public else
                                                                 "積み上げは済んでいるので、導入・公開の前の設定・公開まで進めます（20〜40 分。途中で何回か入力を求めます）。" if releases_done(full, exp) else
                                                                 "5〜7 時間かかります。電源につなぎ、ノートの蓋は閉じないでください。"))
    conf = WORK / "confirmed.txt"
    if not conf.exists() or conf.read_text(encoding="utf-8") != f"{login} {full}":
        ask(f"このアカウントとリポで始めます。よければ、データのリポの名前（{full}）を入力してください。", expect=full)
        conf.write_text(f"{login} {full}", encoding="utf-8")
    else:
        ok("確認済み（続きから進めます）")

    t0 = time.time()
    wake = keep_awake()
    autostart(True)
    try:
        git_auth()
        if public:      # 公開済み：まず規則（公開の直後に止まった場合に備える）。導入まで済んでいることを読み取りで確かめ、公開の後の設定から続ける
            ensure_ruleset(full)
            clone = setup_clone("citygml", full, login, uid, HERE)
            if not intro_done(clone, exp):
                stop(f"{full} は公開済みですが、導入まで済んでいません。準備の担当に連絡してください。")
            ok("積み上げと導入：済み（公開済み）")
            push_tools(tools, login, uid, bad)
        else:
            if releases_done(full, exp):      # 6つのリリースまで積み上げ済み：GitHub への一連の操作は確かめられているので、自己診断は省く
                ok("積み上げ（6つのリリースまで）は済んでいるので、自己診断は省きます")
            else:
                selftest(owner, login, uid, scopes)
            say("\n4. 本番の積み上げ")
            stack(HERE, "citygml", full, login, uid, "本番")
            push_tools(tools, login, uid, bad)
            if not exp.get("_until"):      # 導入まで済んだ後だけ（積み上げの途中で止める回は、公開の前の設定をしない）
                prepublic(full, cfg, texts, exp)
        if not exp.get("_until"):
            publish_flow(full, tools, cfg, texts)
    except SystemExit as e:
        if e.code not in (0, None):      # 人が見る必要のある止まり方：再起動の後に自動で始めない
            autostart(False)
        raise
    finally:
        wake()
    autostart(False)
    if exp.get("_until"):
        summary(full, tools, t0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        say("\n中断しました。もう一度起動すると、ここから続けます。")
        autostart(False)
        sys.exit(130)
    except Exception:      # 想定していない失敗：理由を記録に残して止める（再起動の後に自動では始めない）
        import traceback
        say(f"\n[止めました] 想定していないエラーです。この画面の内容（{LOG}）を準備の担当に伝えてください。\n\n{traceback.format_exc()}")
        autostart(False)
        sys.exit(1)

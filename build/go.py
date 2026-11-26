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
    v = input("> ").strip()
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


def ensure_login(want_delete):
    scopes = "workflow,delete_repo" if want_delete else "workflow"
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
    if "workflow" not in have or "repo" not in have:
        say("  ログインの権限が足りないので、追加します（ブラウザが開きます）。")
        subprocess.run(["gh", "auth", "refresh", "--hostname", "github.com", "--scopes", scopes])
        have = _scopes()
        if "workflow" not in have or "repo" not in have:
            stop("ログインの権限（repo・workflow）が付いていません。")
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


def preflight(want_delete):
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
    login, uid, scopes = ensure_login(want_delete)
    if bad.search(login):
        stop(f"gh のログイン（{login}）は、この作業に使えないアカウントです。`gh auth logout` のあと、区のアカウントでログインしてください。")
    ok(f"GitHub のログイン：{login}（ID {uid}）")
    free = shutil.disk_usage(Path.home()).free / 1e9
    need = float(os.environ.get("GO_MIN_FREE_GB", "12"))
    if free < need:
        stop(f"ディスクの空きが {free:.0f}GB です。{need:.0f}GB 以上あけてください。")
    ok(f"ディスクの空き：{free:.0f}GB")
    return login, uid, scopes, bad


def load_kit(kit):
    exp = json.loads((kit / "expected.json").read_text(encoding="utf-8"))
    conf = json.loads((kit / "releases.json").read_text(encoding="utf-8"))
    texts = json.loads((kit / "city_overlay" / "pr_texts.json").read_text(encoding="utf-8"))
    until = (kit / "until.txt").read_text(encoding="utf-8").strip() if (kit / "until.txt").exists() else None      # この版のリリースまでで終える一式（導入は別の回）
    last_ok = exp["steps"][-1]["title"].startswith("[") and "仕上げ：" in exp["steps"][-1]["title"] if until else exp["steps"][-1]["title"] == texts["intro_title"]
    if set(exp["tags"]) != {r["tag"] for r in conf["releases"]} or not last_ok:
        stop(f"予行の記録（{kit.name}/expected.json）が最後まで揃っていません。")
    exp["_until"] = until
    return exp


# ---- リポ ----

def repo_info(full):
    code, out, err = sh("gh", "repo", "view", full, "--json", "nameWithOwner,isPrivate,isEmpty,viewerPermission,visibility")
    return (json.loads(out), "") if code == 0 else (None, err)


def ensure_repo(full):
    """リポを確かめる（無ければ空の非公開リポとして作る）。→ 空かどうか。"""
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
    if not v["isPrivate"]:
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


def run_replay(kit, clone, full, exp):
    """積み上げる。一時的な失敗（通信・時間切れ・スリープ明け）で止まったら、つながるのを待って続きから自動でやり直す。
    中身の問題（予行と違う、名義、検査の不合格）と、同じところで進まない失敗が続いた場合だけ、人を呼ぶ。"""
    args = ["--prep", str(kit / "prep.git"), "--overlay", str(kit / "city_overlay"), "--city-template", str(kit / "city_template_snapshot"),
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
    empty = ensure_repo(full)
    if not empty:
        ok(f"{full} には既に中身がある（置き直さない）")
        return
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
    for c in (["commit", "-q", "-m", "最初のコミット：組み立て・履歴のスクリプトと、履歴を作った道具"], ["remote", "add", "origin", f"https://github.com/{full}.git"]):
        sh("git", "-C", str(clone), *c, check=True)
    sh("git", "-C", str(clone), "push", "-q", "origin", "main", check=True)
    ok(f"{full} に置いた")


def summary(full, tools, t0):
    text = f"""
完了しました（{time.strftime('%Y-%m-%d %H:%M')}、{(time.time() - t0) / 3600:.1f} 時間）。

  データのリポ：https://github.com/{full}（非公開。最初のコミットから、各年度のリリース、4dcitygml の導入まで）
  道具のリポ：  https://github.com/{tools}（非公開）

どちらも非公開のままです。
このあと行うこと（今回の作業の外）：画面での確認、4dcitygml の導入、公開への切り替えと、その後の設定。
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
    login, uid, scopes, bad = preflight(want_delete)
    cfg = json.loads((HERE / "city_overlay" / "4dcitygml.json").read_text(encoding="utf-8"))
    texts = json.loads((HERE / "city_overlay" / "pr_texts.json").read_text(encoding="utf-8"))
    full, tools = cfg["repo"], texts["tools_repo"]
    owner = full.split("/")[0]
    exp = load_kit(HERE)

    say("\n2. 確認")
    say(f"  GitHub のアカウント：{login}\n  データのリポ：{full}\n  道具のリポ：  {tools}\n  （無ければ、空の非公開リポとして作ります）\n"
        f"  手順 {len(exp['steps'])}、リリース {len(exp['tags'])}。5〜7 時間かかります。電源につなぎ、ノートの蓋は閉じないでください。")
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
        selftest(owner, login, uid, scopes)
        say("\n4. 本番の積み上げ")
        stack(HERE, "citygml", full, login, uid, "本番")
        push_tools(tools, login, uid, bad)
    except SystemExit as e:
        if e.code not in (0, None):      # 人が見る必要のある止まり方：再起動の後に自動で始めない
            autostart(False)
        raise
    finally:
        wake()
    autostart(False)
    summary(full, tools, t0)


if __name__ == "__main__":
    try:
        main()
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception:      # 想定していない失敗：理由を記録に残して止める（再起動の後に自動では始めない）
        import traceback
        say(f"\n[止めました] 想定していないエラーです。この画面の内容（{LOG}）を準備の担当に伝えてください。\n\n{traceback.format_exc()}")
        autostart(False)
        sys.exit(1)

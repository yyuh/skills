#!/usr/bin/env python3
"""攒稿总队列：内容先写好攒着，用户扫一次码，一口气全部存进草稿箱。

背景：公众号后台登录态随时会掉，掉一次就得人工扫码。所以策略改成——
平时把文章全部产出攒进队列（排版+校验+封面+插图全做完），用户三五天扫一次码，
本脚本一次把队列里所有「未入库」的篇目串行存完，中间不再打扰。

队列文件：outputs/backlog.json

用法：
  python scripts/backlog.py list                    # 看队列与状态
  python scripts/backlog.py add --key ... --title ... # 手工加一篇（一般由批次脚本加）
  python scripts/backlog.py run                     # 存完所有 pending（第一篇章等扫码 1200s）
  python scripts/backlog.py run --scan 1800 --scan-rest 60
  python scripts/backlog.py verify                  # 对已入库的逐篇复核图位与封面
  python scripts/backlog.py mark <key> <appmsgid>   # 手工登记（比如后台手工存过）

状态：pending（待存）/ draft（已入库）/ need_login（卡登录）/ failed（脚本报错）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
O = ROOT / "outputs"
QUEUE = O / "backlog.json"
PY = r"C:\Users\18480\AppData\Local\Microsoft\WindowsApps\python.exe"
PROFILE = ROOT / ".gzh-profile-dir"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load():
    if not QUEUE.is_file():
        log(f"ERR: 队列不存在 {QUEUE}")
        sys.exit(1)
    return json.loads(QUEUE.read_text(encoding="utf-8"))


def save(q):
    q["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    QUEUE.write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")


def pending(q):
    return [it for it in q["items"] if it.get("status") != "draft"]


def clean_locks():
    time.sleep(2)
    for name in ("lockfile", "DevToolsActivePort", "SingletonLock"):
        p = PROFILE / name
        if p.exists():
            try:
                p.unlink()
            except Exception as e:
                log(f"lock 清理失败 {name}: {e}")


def cmd_list(q):
    print(f"{'批':<6}{'序号':<5}{'状态':<12}{'appmsgid':<12}{'类型':<14}标题")
    print("-" * 96)
    for it in q["items"]:
        print(f"{it['batch']:<6}{it['n']:<5}{it.get('status',''):<12}"
              f"{it.get('appmsgid','') or '-':<12}{it.get('kind',''):<14}{it['title']}")
    n_draft = sum(1 for it in q["items"] if it.get("status") == "draft")
    print("-" * 96)
    print(f"共 {len(q['items'])} 篇，已入库 {n_draft}，待存 {len(pending(q))}")
    return 0


def cmd_run(q, a):
    todo = pending(q)
    if not todo:
        log("队列里没有待存篇目，全部已入库")
        return 0
    log(f"待存 {len(todo)} 篇；第一篇等扫码 {a.scan}s，后续每篇最多等 {a.scan_rest}s")

    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    first = True
    for it in todo:
        if a.only and it["key"] != a.only:
            continue
        html = ROOT / it["html"]
        if not html.is_file():
            log(f"ERR: 缺 HTML {html}")
            it["status"] = "failed"
            save(q)
            continue
        wait = a.scan if first else a.scan_rest
        cmd = [PY, str(ROOT / "scripts" / "publish_full_v2.py"), str(html),
               "--title", it["title"], "--cover", str(ROOT / it["cover"]),
               "--body-images"] + [str(ROOT / p) for p in it["images"]] + \
              ["--wait-scan", str(wait)]
        clean_locks()
        if a.dry_run:
            log(f"[{it['key']}] 将要执行：{' '.join(x if ' ' not in x else chr(34)+x+chr(34) for x in cmd[1:])}")
            first = False
            continue
        log(f"[{it['key']}] 存稿中 …")
        t0 = time.time()
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="ignore", env=env)
        out = (p.stdout or "") + (p.stderr or "")
        (O / f"pub_{it['key']}.log").write_text(out, encoding="utf-8")

        if "DONE: 已存入草稿箱" in out:
            m = re.search(r"appmsgid=(\d+)", out)
            it["appmsgid"] = m.group(1) if m else ""
            it["status"] = "draft"
            it["secs"] = round(time.time() - t0)
            it["card"] = "ok" if "'card': 1" in out else "MISSING"
            save(q)
            first = False
            log(f"[{it['key']}] OK appmsgid={it['appmsgid']} ({it['secs']}s) 名片={it['card']}")

            # 【2026-12-10 双保险】存完立即复核：真删末尾残留封面 + 校验图数/封面。
            # publish_full_v2 的源头真删若意外失败，这里兜底。复核脚本已改动态路径。
            if it["appmsgid"] and not getattr(a, "no_verify", False):
                exp = len(it["images"])
                vout = ""
                try:
                    vp = subprocess.run([PY, str(O / "1029_verify.py"), it["appmsgid"], str(exp)],
                                        cwd=str(ROOT), capture_output=True, text=True,
                                        encoding="utf-8", errors="ignore", env=env, timeout=180)
                    vout = (vp.stdout or "") + (vp.stderr or "")
                    (O / f"verify_{it['key']}.log").write_text(vout, encoding="utf-8")
                    rm = re.search(r"REAL_IMGS\s*:\s*(\d+)", vout)
                    got = int(rm.group(1)) if rm else -1
                    cover_in_body = "COVER_IS_BODY_IMG: True" in vout
                    if got == exp and not cover_in_body:
                        log(f"[{it['key']}] 复核通过：正文 {got} 张图，封面独立")
                    else:
                        log(f"[{it['key']}] WARN 复核异常：正文 {got}/{exp} 张，封面残留={cover_in_body}（详见 verify_{it['key']}.log）")
                except Exception as _ve:
                    log(f"[{it['key']}] WARN 复核脚本异常：{_ve}")
            continue

        tail = [l for l in out.splitlines() if l.strip()][-6:]
        print("\n".join(tail), flush=True)
        if "NEED-LOGIN" in out or ("扫码" in out and "超时" in out):
            it["status"] = "need_login"
            save(q)
            log("RESULT: 需要扫码。扫完直接重跑本命令，已入库的会自动跳过。")
            return 2
        it["status"] = "failed"
        save(q)
        log(f"[{it['key']}] FAILED —— 详见 outputs/pub_{it['key']}.log")

    left = pending(q)
    if left:
        log(f"RESULT: 还剩 {len(left)} 篇待存（状态见 backlog.py list）")
        return 2
    log("RESULT: ALL_DONE 队列已清空")
    return 0


def cmd_verify(q, a):
    done = [it for it in q["items"] if it.get("appmsgid")]
    if not done:
        log("没有已入库篇目可复核")
        return 1
    bad = []
    for it in done:
        exp = len(it["images"])
        log(f"[{it['key']}] 复核 appmsgid={it['appmsgid']}（期望 {exp} 张正文图）…")
        p = subprocess.run([PY, str(O / "1029_verify.py"), it["appmsgid"], str(exp)],
                           cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="ignore")
        out = (p.stdout or "") + (p.stderr or "")
        (O / f"verify_{it['key']}.log").write_text(out, encoding="utf-8")
        keep = [l for l in out.splitlines() if re.search(r"REAL_IMGS|BODY_IMG|封面|COVER|残留|OK|ERR", l)]
        print("\n".join(keep[-6:]) or out.strip()[-300:], flush=True)
        if re.search(r"REAL_IMGS\s*[=:]\s*(\d+)", out):
            got = int(re.search(r"REAL_IMGS\s*[=:]\s*(\d+)", out).group(1))
            if got != exp:
                bad.append(it["key"])
    if bad:
        log(f"RESULT: 需人工处理 —— {', '.join(bad)}")
        return 2
    log("RESULT: 全部复核通过")
    return 0


def cmd_add(q, a):
    it = {"batch": a.batch, "n": a.n, "key": a.key, "kind": a.kind,
          "title": a.title, "html": a.html, "cover": a.cover,
          "images": a.images, "status": "pending", "appmsgid": "", "secs": 0}
    q["items"] = [x for x in q["items"] if x["key"] != a.key] + [it]
    save(q)
    log(f"已加入队列：{a.key}")
    return 0


def cmd_mark(q, a):
    for it in q["items"]:
        if it["key"] == a.key:
            it["appmsgid"] = a.appmsgid
            it["status"] = "draft"
            save(q)
            log(f"已登记 {a.key} → {a.appmsgid}")
            return 0
    log(f"ERR: 队列里没有 {a.key}")
    return 1


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("--only", default="", help="只跑某一篇（key）")
    r.add_argument("--scan", type=int, default=1200, help="第一篇等扫码秒数")
    r.add_argument("--scan-rest", type=int, default=90, help="后续篇等扫码秒数（防中途掉线空等）")
    r.add_argument("--dry-run", action="store_true", help="只打印将要执行的命令，不真跑")
    r.add_argument("--no-verify", action="store_true", help="存后跳过复核（默认每篇存完自动复核删残留）")
    sub.add_parser("verify")
    ad = sub.add_parser("add")
    ad.add_argument("--key", required=True)
    ad.add_argument("--title", required=True)
    ad.add_argument("--html", required=True)
    ad.add_argument("--cover", required=True)
    ad.add_argument("--images", nargs="+", required=True)
    ad.add_argument("--batch", default="")
    ad.add_argument("--n", type=int, default=0)
    ad.add_argument("--kind", default="")
    mk = sub.add_parser("mark")
    mk.add_argument("key")
    mk.add_argument("appmsgid")
    a = ap.parse_args()

    q = load()
    if a.cmd == "list":
        return cmd_list(q)
    if a.cmd == "run":
        return cmd_run(q, a)
    if a.cmd == "verify":
        return cmd_verify(q, a)
    if a.cmd == "add":
        return cmd_add(q, a)
    return cmd_mark(q, a)


if __name__ == "__main__":
    sys.exit(main())

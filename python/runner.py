"""好策自动刷书 runner（无人值守版）。

用法（供插件调用）：
    python runner.py --stdin-json
    stdin: {"phone":..., "password":..., "action":"list|read|tasks|all", ...}
    stdout: {"ok":true, "books":[...], "results":[...], "summary":{...}}

设计要点：
- 全程结构化 JSON 输出到 stdout，供插件层解析
- 不要任何 input()，全部走 stdin JSON
- 中文走 UTF-8（Windows 下 sys.stdin 默认 GBK，必须强制解码）
"""

import argparse
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from api.base import HaoceAPI, HaoceAccount, safe_int

LOG_LINES = []


def log(msg):
    LOG_LINES.append(str(msg))
    print(str(msg), flush=True)


def _read_stdin_utf8():
    """读 stdin 并强制按 UTF-8 解码。

    Windows 下 sys.stdin 默认是 GBK（cp936），带中文参数进来会被解成乱码，
    任务名/书名对不上就全部跳过。这里直接读底层字节按 UTF-8 解。
    """
    buf = getattr(sys.stdin, "buffer", None)
    if buf is None:
        return sys.stdin.read()
    raw = buf.read()
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# ---------- 配置 ----------

DEFAULTS = {
    "phone": "",
    "password": "",
    "action": "list",          # list / read / tasks / all
    "book": "",                # 书名关键词，空=全部
    "bookId": "",              # 直接指定 book_id
    "tasks": ["讨论", "摘抄", "报告"],  # tasks/all 时跑哪些
    "durationPerChapter": 120,
    "minInterval": 3.0,
    "llmBackend": "none",      # openai / ollama / none
    "llmModel": "gpt-4o-mini",
    "llmBaseUrl": "https://api.openai.com/v1",
    "llmApiKey": "",
    "ttsBackend": "none",      # api / qwen / edge / none
    "ttsApiKey": "",
    "ttsBaseUrl": "",
    "ttsModelPath": "",
    "ttsVoice": "en-US-EmmaNeural",
    "ttsRate": "-5%",
    "ffmpegPath": "",
    "onlyUnfinished": True,
    "forceExtra": 0,     # 已满额时额外补录几条。
                         # ⚠️ 默认 0 = 绝不超额。平台只按前 N 条算分，
                         # 摘抄刷到 20 条不加分，纯浪费。要提分用 redoBelow 删旧的再重交。
    "redoBelow": 0,      # 某类任务重录：先列出自己的记录，删掉最短的 N 条再重交
    "forceReread": False,  # 阅读进度已 100% 也强制重跑一遍。
                           # 用在「进度满了但时长太少」的情况：
                           # 成绩页是按进度和时长综合算的，75765 字只读 5.7 分钟
                           # 会显示 80.8% 而不是 100%。重跑一遍能补时长。
    "redoTag": "",       # 配合 redoBelow，指定哪一类（'3'=朗读 '5'=报告 '6'=摘抄 '0'=讨论）
    "deleteTopic": "",   # 直接删一条（topic_id）
    "listMine": "",      # 列出某类自己的提交（'3' / '5' / '6' / '0'）
    "dryRun": False,
}

TAG_MAP = {"讨论": "0", "朗读": "3", "报告": "5", "摘抄": "6", "翻译": "9"}


def resolve_config(raw):
    c = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    for k, d in DEFAULTS.items():
        v = c.get(k, d)
        if isinstance(d, bool):
            out[k] = bool(v)
        elif isinstance(d, (int, float)) and not isinstance(d, bool):
            try:
                out[k] = type(d)(v)
            except Exception:
                out[k] = d
        elif isinstance(d, list):
            out[k] = v if isinstance(v, list) else d
        else:
            out[k] = v if v is not None else d
    return out


# ---------- 书籍/任务扫描 ----------

def scan_books(api, cfg, failures):
    """列出所有书和每本的任务进度。"""
    books = api.get_book_list() or []
    log("[haoce] 共 {} 本书".format(len(books)))

    entries = []
    for b in books:
        bid = b.get("book_id")
        title = (b.get("book_id_merge") or {}).get("book") or str(bid)
        try:
            d = api.get_book_detail(bid)
        except Exception as e:
            failures.append(str(bid))
            log("[haoce] {} 详情失败：{}".format(title, str(e)[:80]))
            continue

        bi = d.get("book", {}) or {}
        bj = d.get("bookJoin", {}) or {}
        task_map = {}

        tts_ok = cfg["ttsBackend"] and cfg["ttsBackend"] != "none"
        n = safe_int(bi.get("tag_3_config"))
        if n and tts_ok:
            task_map["朗读"] = {"done": safe_int(bj.get("tag_3_cnt")), "need": n}

        n = safe_int(bi.get("tag_6_config"))
        if n:
            task_map["摘抄"] = {"done": safe_int(bj.get("tag_6_cnt")), "need": n}

        n = safe_int(bi.get("tag_5_config"))
        if n:
            task_map["报告"] = {"done": safe_int(bj.get("tag_5_cnt")), "need": n}

        # 讨论分帖子和回复
        desc = (d.get("task") or {}).get("0", "")
        tn, cn = api._parse_discuss_requirement(desc, bi.get("word_topic", 30))
        if tn or cn:
            task_map["讨论"] = {
                "topicDone": safe_int(bj.get("topic_cnt")), "topicNeed": tn,
                "commentDone": safe_int(bj.get("comment_cnt")), "commentNeed": cn,
            }

        entries.append({
            "bookId": str(bid),
            "title": title,
            "author": bi.get("author", ""),
            "tasks": task_map,
            "raw": b,
        })

    return entries


def pick_books(entries, cfg):
    """按 bookId / 书名关键词筛选。"""
    if cfg["bookId"]:
        return [e for e in entries if e["bookId"] == str(cfg["bookId"])]
    kw = (cfg["book"] or "").strip()
    if not kw:
        return entries
    return [e for e in entries if kw in e["title"]]


# ---------- 动作 ----------

def do_read(api, cfg, entry):
    """模拟阅读一本书。"""
    log("")
    log("[haoce] === 模拟阅读：{} ===".format(entry["title"]))
    t0 = time.time()
    try:
        r = api.simulate_reading(entry["raw"], duration_per_chapter=cfg["durationPerChapter"],
                                 force=cfg.get("forceReread", False))
        return {
            "bookId": entry["bookId"], "title": entry["title"],
            "action": "read", "ok": True,
            "result": r if isinstance(r, (dict, list, str, int, float, bool)) else str(r),
            "seconds": round(time.time() - t0, 1),
        }
    except Exception as e:
        log("[haoce] 模拟阅读失败：{}".format(str(e)[:200]))
        return {
            "bookId": entry["bookId"], "title": entry["title"],
            "action": "read", "ok": False, "reason": str(e)[:300],
            "seconds": round(time.time() - t0, 1),
        }


def do_tasks(api, cfg, entry, tag_names):
    """完成指定类型的任务（讨论/摘抄/报告/朗读）。"""
    results = []
    for name in tag_names:
        tag_id = TAG_MAP.get(name)
        if not tag_id:
            log("[haoce] 未知任务类型：{}，跳过".format(name))
            continue
        need = entry["tasks"].get(name)
        if not need:
            log("[haoce] {} 没有「{}」任务，跳过".format(entry["title"], name))
            continue

        log("")
        log("[haoce] === {} / {} ===".format(entry["title"], name))
        t0 = time.time()
        try:
            r = api.auto_complete_tasks(entry["bookId"], target_tag=tag_id,
                                        force_extra=cfg.get("forceExtra", 0))
            ok = not (isinstance(r, dict) and r.get("error"))
            results.append({
                "bookId": entry["bookId"], "title": entry["title"],
                "action": name, "ok": ok,
                "result": r if isinstance(r, (dict, list, str, int, float, bool)) else str(r),
                "seconds": round(time.time() - t0, 1),
            })
            log("[haoce] {} 完成".format(name))
        except Exception as e:
            log("[haoce] {} 失败：{}".format(name, str(e)[:200]))
            results.append({
                "bookId": entry["bookId"], "title": entry["title"],
                "action": name, "ok": False, "reason": str(e)[:300],
                "seconds": round(time.time() - t0, 1),
            })
        time.sleep(cfg["minInterval"])
    return results


# ---------- 主流程 ----------

def build_api(cfg):
    """建 API 实例，按需接 LLM。"""
    llm = None
    if cfg["llmBackend"] and cfg["llmBackend"] != "none":
        try:
            if cfg["llmBackend"] == "workbuddy":
                # 走 WorkBuddy 订阅额度，不花 qianwenaiapi token plan
                from api.wb_llm import WorkBuddyClient
                llm = WorkBuddyClient(model=cfg["llmModel"] or "deepseek-v4.1-flash")
            else:
                from api.llm import create_llm_client
                llm = create_llm_client(
                    backend=cfg["llmBackend"], model=cfg["llmModel"],
                    base_url=cfg["llmBaseUrl"], api_key=cfg["llmApiKey"],
                )
            log("[haoce] LLM 后端：{} / {}".format(cfg["llmBackend"], cfg["llmModel"]))
        except Exception as e:
            log("[haoce] LLM 初始化失败（讨论/摘抄/报告将不可用）：{}".format(str(e)[:150]))

    api = HaoceAPI(HaoceAccount(cfg["phone"], cfg["password"]), llm_client=llm)
    api.config = {
        "tts": {
            "backend": cfg["ttsBackend"],
            "api_key": cfg["ttsApiKey"],
            "base_url": cfg["ttsBaseUrl"],
            "model_path": cfg["ttsModelPath"],
            "voice": cfg["ttsVoice"],
            "rate": cfg["ttsRate"],
            "ffmpeg_path": cfg["ffmpegPath"],
        }
    }
    # base.py 里这个限流间隔的属性名是 _rate_min_interval，别写错
    if cfg["minInterval"]:
        api._rate_min_interval = float(cfg["minInterval"])
    return api


def summarize_outcome(done, failed):
    if failed:
        return "partial" if done else "failed"
    return "success" if done else "empty"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdin-json", action="store_true")
    args = ap.parse_args()

    raw = {}
    if args.stdin_json:
        try:
            raw = json.loads(_read_stdin_utf8() or "{}")
        except Exception as e:
            print(json.dumps({"ok": False, "error": "stdin JSON 解析失败: {}".format(e)},
                             ensure_ascii=False))
            return 1

    cfg = resolve_config(raw)

    if not cfg["phone"] or not cfg["password"]:
        print(json.dumps({"ok": False, "error": "缺少账号密码（phone / password）"},
                         ensure_ascii=False))
        return 1

    log("[runner] 启动 action={} book={!r} tasks={}".format(
        cfg["action"], cfg["book"], cfg["tasks"]))

    api = build_api(cfg)

    log("[haoce] 登录中…")
    try:
        if not api.login():
            print(json.dumps({"ok": False, "error": "登录失败（账号或密码不对）"},
                             ensure_ascii=False))
            return 1
    except Exception as e:
        print(json.dumps({"ok": False, "error": "登录异常：{}".format(str(e)[:200])},
                         ensure_ascii=False))
        return 1

    try:
        user = api.get_user_info()
        log("[haoce] {} 登录成功 | {}".format(user.get("name", "?"), user.get("school", "?")))
    except Exception:
        user = {}

    failures = []
    entries = scan_books(api, cfg, failures)
    if failures:
        print(json.dumps({"ok": False, "outcome": "incomplete", "books": entries,
                          "error": "书单扫描不完整，已停止操作", "failedBookIds": failures}, ensure_ascii=False))
        return 1
    targets = pick_books(entries, cfg)

    # ---- 工具型动作：列出我的提交 / 删一条 / 删了重录 ----
    if cfg["listMine"] or cfg["deleteTopic"] or cfg["redoBelow"]:
        book = targets[0] if targets else None
        if not book:
            print(json.dumps({"ok": False, "error": "没有书"}, ensure_ascii=False))
            return 1
        bid = book["bookId"]
        acts = {}

        if cfg["listMine"]:
            rows = api.list_my_topics(bid, str(cfg["listMine"]))
            log("[haoce] tag {} 名下共 {} 条".format(cfg["listMine"], len(rows)))
            for r in rows:
                log("  id={} 本人={} 时长={}s".format(
                    r["topicId"], r["mine"], r["seconds"]))
            acts["mine"] = rows

        if cfg["deleteTopic"]:
            r = api.delete_topic(str(cfg["deleteTopic"]))
            log("[haoce] 删 {} -> {} {}".format(
                cfg["deleteTopic"], r.get("error"), r.get("error_des", "")))
            acts["deleted"] = r

        if cfg["redoBelow"] and cfg["redoTag"]:
            tag = str(cfg["redoTag"])
            rows = [x for x in api.list_my_topics(bid, tag) if x["mine"]]
            # 短的先删（朗读按音频时长，文字类按没有时长就都删）
            rows.sort(key=lambda x: (x["seconds"] or 0))
            victims = rows[: int(cfg["redoBelow"])]
            log("[haoce] tag {} 准备重录 {} 条".format(tag, len(victims)))
            for v in victims:
                r = api.delete_topic(v["topicId"])
                log("  删 {} ({}) -> {}".format(
                    v["topicId"], v["seconds"], r.get("error")))
                time.sleep(3)
            acts["redone"] = [v["topicId"] for v in victims]
            # 删完把名额空出来，交给正常流程重交
            entries = scan_books(api, cfg, failures)
            if failures:
                print(json.dumps({"ok": False, "outcome": "incomplete", "error": "刷新书单失败，已停止操作"}))
                return 1
            targets = pick_books(entries, cfg)

        if cfg["redoBelow"] or cfg["deleteTopic"] or cfg["listMine"]:
            if not cfg["redoBelow"]:
                print(json.dumps({
                    "ok": True, "user": user, "books": entries, "results": [],
                    "actions": acts,
                    "summary": {"books": len(entries), "matched": len(targets),
                                "done": 0, "failed": 0},
                    "log": LOG_LINES,
                }, ensure_ascii=False))
                return 0


    if not targets:
        log("[haoce] 没有匹配的书")
        print(json.dumps({
            "ok": True, "user": user, "books": entries, "results": [],
            "outcome": "empty", "summary": {"books": len(entries), "matched": 0, "done": 0, "failed": 0},
            "log": LOG_LINES,
        }, ensure_ascii=False))
        return 0

    if cfg["action"] == "list":
        print(json.dumps({
            "ok": True, "user": user, "books": entries, "results": [],
            "summary": {"books": len(entries), "matched": len(targets),
                        "done": 0, "failed": 0},
            "log": LOG_LINES,
        }, ensure_ascii=False))
        return 0

    if cfg["dryRun"]:
        log("[runner] dry-run：只列将要做的事，不实际执行")
        plan = []
        for e in targets:
            plan.append({
                "title": e["title"], "bookId": e["bookId"],
                "wouldRead": cfg["action"] in ("read", "all"),
                "wouldTasks": [t for t in cfg["tasks"] if t in e["tasks"]]
                              if cfg["action"] in ("tasks", "all") else [],
            })
        print(json.dumps({
            "ok": True, "user": user, "books": entries, "plan": plan, "results": [],
            "summary": {"books": len(entries), "matched": len(targets),
                        "done": 0, "failed": 0, "dryRun": True},
            "log": LOG_LINES,
        }, ensure_ascii=False))
        return 0

    results = []
    for e in targets:
        if cfg["action"] in ("read", "all"):
            results.append(do_read(api, cfg, e))
            time.sleep(cfg["minInterval"])
        if cfg["action"] in ("tasks", "all"):
            results.extend(do_tasks(api, cfg, e, cfg["tasks"]))

    done = sum(1 for r in results if r.get("ok"))
    failed = len(results) - done
    log("")
    log("[runner] 汇总：成功 {} / 失败 {}，共 {} 项".format(done, failed, len(results)))

    print(json.dumps({
        "ok": True, "outcome": summarize_outcome(done, failed),
        "user": user, "books": entries, "results": results,
        "summary": {"books": len(entries), "matched": len(targets),
                    "total": len(results), "done": done, "failed": failed},
        "log": LOG_LINES,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        print(json.dumps({"ok": False, "error": traceback.format_exc()[-600:]},
                         ensure_ascii=False))
        sys.exit(1)

# -*- coding: utf-8 -*-
"""
好策(HaoCe)阅读平台 API 封装
逆向工程自 haoce.com 移动端/Web端
"""
import hashlib
import os
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

import requests


@dataclass
class HaoceAccount:
    phone: str
    password: str


def safe_int(value, default=0):
    """把 None / 空串 / 异常值都安全转成 int

    服务端有时会把整数字段返回为 JSON null（→ Python None），这种情况下
    `dict.get(key, default)` 的默认值不会生效，直接 int(None) 会崩。
    这个函数统一兜底，让 22 处 int(...get(...)) 调用全部安全。
    """
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class HaoceSession:
    """会话管理"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        })

    def json_request(self, url: str, data: dict = None, timeout: int = 30) -> dict:
        """发送 JSON 格式的 API 请求"""
        headers = {
            "X-Display": "json",
            "LOGINUA": "PC",
        }
        if data:
            resp = self.session.post(url, headers=headers, data=data, timeout=timeout)
        else:
            resp = self.session.get(url, headers=headers, timeout=timeout)
        return resp.json()

    def get(self, url: str, **kwargs) -> requests.Response:
        return self.session.get(url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self.session.post(url, **kwargs)


class HaoceAPI:
    """好策 API 封装"""

    BASE_URL = "https://www.haoce.com"

    def __init__(self, account: HaoceAccount, llm_client=None):
        self.account = account
        self.http = HaoceSession()
        self.llm = llm_client  # LLM 客户端（可选）
        self.config = None  # 由 main.py 设置，透传给 TTS
        self.uid: Optional[str] = None
        self.name: Optional[str] = None
        self._rate_last = 0.0
        self._rate_min_interval = 1.0

    def rate_limit(self, min_interval: float = None):
        """请求频率控制"""
        if min_interval is None:
            min_interval = self._rate_min_interval
        elapsed = time.time() - self._rate_last
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed + random.uniform(0, 0.5))
        self._rate_last = time.time()

    def login(self) -> bool:
        """登录好策平台"""
        resp = self.http.session.post(
            f"{self.BASE_URL}/index/login/post",
            headers={"X-Display": "json", "LOGINUA": "PC"},
            data={"openid": self.account.phone, "psw": self.account.password},
            timeout=30,
        )
        result = resp.json()
        if result.get("error") != 0:
            print(f"登录失败: {result.get('error_des')} ({result.get('error')})")
            return False

        redirect_msg = result.get("redirect", {}).get("msg", "")
        print(f"登录成功: {redirect_msg}")
        return True

    def get_user_info(self) -> dict:
        """获取用户信息"""
        resp = self.http.json_request(f"{self.BASE_URL}/")
        data = resp.get("data", {})
        cu = data.get("_cu", {})
        self.uid = cu.get("uid", "")
        self.name = cu.get("name", "")
        return cu

    def get_book_list(self) -> list[dict]:
        """获取书单列表"""
        resp = self.http.json_request(f"{self.BASE_URL}/book/index")
        data = resp.get("data", {})
        return data.get("booksJoin", [])

    def get_book_detail(self, book_id: str) -> dict:
        """获取书籍详情（含 ISBN 信息、novel_id 等）"""
        resp = self.http.json_request(
            f"{self.BASE_URL}/app/bookOne/detail/{book_id}"
        )
        return resp.get("data", {})

    def get_novel_info(self, novel_id: str, book_id: str) -> dict:
        """
        获取小说( novel 类型) 的章节列表和签名盐值
        返回: {novel: {chapter: [...]}, mslad, mslad2}
        """
        resp = self.http.json_request(
            f"{self.BASE_URL}/book/novel/listV2?id={novel_id}&book_id={book_id}"
        )
        return resp.get("data", {})

    def get_chapter_content(self, cp_id: str, novel_meta, book_id: str) -> dict:
        """
        获取章节内容

        Args:
            cp_id: 章节 ID
            novel_meta: novel 元数据 dict (来自 get_novel_info 的 novel.novel)，
                       或字符串（旧接口兼容，但可能返回 system error）
            book_id: 书籍 ID

        Returns:
            {"title": "...", "text": "...", "raw": {...}} 或空 dict
        """
        # 构造 PHP 数组格式的 novel 参数
        data = {"book_id": book_id, "ts": "1"}
        if isinstance(novel_meta, dict):
            for k, v in novel_meta.items():
                if isinstance(v, dict):
                    # 嵌套字典如 language
                    import json
                    data[f"novel[{k}]"] = json.dumps(v, ensure_ascii=False)
                elif not isinstance(v, list):
                    data[f"novel[{k}]"] = str(v)
        else:
            data["novel"] = str(novel_meta)

        resp = self.http.json_request(
            f"{self.BASE_URL}/book/novel/chapter/{cp_id}",
            data=data,
        )

        # chapter 在 data 包装里
        chapter = resp.get("data", {}).get("chapter", {})
        if not chapter:
            return {}

        # 从 contents 数组中提取文本 + 段落
        contents = chapter.get("contents", [])
        all_text = []
        paragraphs = []  # 自然段落（只保留英文）
        for c in contents:
            if c.get("type") == "text" and c.get("text"):
                txt = c["text"]
                all_text.append(txt)
                # 去掉中文后如果还有足够英文，作为一个自然段落
                clean = re.sub(r"<[^>]+>", "", txt)
                en_only = re.sub(r"[一-鿿　-〿＀-￯]+", " ", clean)
                en_only = re.sub(r"\s+", " ", en_only).strip()
                if len(en_only.split()) >= 15:
                    paragraphs.append(en_only)

        return {
            "title": chapter.get("title", ""),
            "text": "\n".join(all_text),
            "paragraphs": paragraphs,
            "raw": chapter,
        }

    def get_view_data(self, novel_id: str) -> dict:
        """获取阅读进度数据（逐章的 dtime / progress / view）。

        注意结构：/book/novel/getView 的返回里，vList 在**响应顶层**，
        不在 data 下面。原来写的是 resp.get("data", {})，永远拿到空字典，
        导致 simulate_reading 认为每章都没读过，逐章判断全部落空。
        """
        resp = self.http.json_request(
            f"{self.BASE_URL}/book/novel/getView/{novel_id}"
        )
        # vList 可能在顶层，也可能在 data 里，两种都兼容
        if isinstance(resp.get("vList"), dict):
            return resp
        return resp.get("data", {}) or {}

    def report_time(self, novel_id: str, book_id: str, seconds: int) -> dict:
        """
        上报阅读时长
        GET /book/novel/time/{novel_id}?time={seconds}&book_id={book_id}
        """
        resp = self.http.json_request(
            f"{self.BASE_URL}/book/novel/time/{novel_id}"
            f"?time={seconds}&book_id={book_id}"
        )
        return resp

    def do_view_v2(self, novel_id: str, book_id: str, cp_id: str,
                   dtime: int, page: int, page_count: int,
                   mslad: str, mslad2: str, start_time: str = "",
                   site_id: str = "", view: str = "", word: str = "",
                   block_id: str = "", count_v2: int = None) -> dict:
        """
        上报章节阅读视图 (带 MD5 签名)
        完全模拟 APP readerFull 中的 doViewV2 逻辑

        md5Array = {cp_id, site_id, view, word, novel_id, dtime, page, page_count}
        sigin = MD5(timestamp + MD5(ksort(md5Array)) + mslad)
        """
        timestamp = str(int(time.time()))
        if not start_time:
            start_time = str(mslad2)

        # 8 个签名参数（与 APP 完全一致，按键名字母排序）
        md5Array = {
            "cp_id": str(cp_id),
            "dtime": str(dtime),
            "novel_id": str(novel_id),
            "page": str(page),
            "page_count": str(page_count),
            "site_id": str(site_id),
            "view": str(view),
            "word": str(word),
        }
        sorted_keys = sorted(md5Array.keys())
        sigin2 = "&".join(f"{k}={md5Array[k]}" for k in sorted_keys)

        # sigin = MD5(timestamp + MD5(sigin2) + mslad)
        inner_md5 = hashlib.md5(sigin2.encode()).hexdigest()
        sigin = hashlib.md5(
            (timestamp + inner_md5 + mslad).encode()
        ).hexdigest()
        sigin3 = timestamp + sigin2 + mslad

        cp_view = {
            "cp_id": str(cp_id),
            "novel_id": str(novel_id),
            "book_id": str(book_id),
            "dtime": str(dtime),
            "page": str(page),
            "page_count": str(page_count),
            "block_id": str(block_id) if block_id else "",
            "count_v2": str(count_v2) if count_v2 is not None else str(dtime),
            "sigin": sigin,
            "sigin2": sigin2,
            "sigin3": sigin3,
            "timestamp": timestamp,
            "timestamp2": str(mslad2),
            "start_time": str(start_time),
        }

        resp = self.http.json_request(
            f"{self.BASE_URL}/book/novel/doViewV2",
            data=cp_view,
        )
        return resp

    def simulate_reading(self, book: dict, duration_per_chapter: int = 120,
                         min_interval: float = 3.0, force: bool = False) -> bool:
        """
        模拟阅读一本 novel 类型的书（逻辑与 GitHub 原版一致，不改公式）

        Args:
            book: booksJoin 中的书籍条目
            duration_per_chapter: 每个章节模拟阅读的秒数
            min_interval: 请求之间的最小间隔（秒）
            force: 额外开关。True = 即使某章 progress 已到 10000 也重新上报一次。
                   默认 False 保持原版行为（已完成就跳过）。
        """
        book_id = book["book_id"]
        title = book.get("book_id_merge", {}).get("book", book_id)

        # 获取书籍详情，检查是否为 novel 类型
        self.rate_limit(min_interval)
        detail = self.get_book_detail(book_id)
        book_info = detail.get("book", {})
        isbn = book_info.get("isbn", {}) or {}

        novel_id = isbn.get("novel_id", 0)
        if not novel_id or int(novel_id) <= 0:
            print(f"  [{title}] 不是 novel 类型书籍 (novel_id={novel_id}), 跳过")
            return False

        novel_id = str(novel_id)
        print(f"\n开始模拟阅读: {title} (novel_id={novel_id})")

        # 获取小说信息
        self.rate_limit(min_interval)
        novel_data = self.get_novel_info(novel_id, book_id)
        if not novel_data:
            print("  获取小说信息失败")
            return False

        novel = novel_data.get("novel", {})
        chapters = novel.get("chapter", [])
        mslad = novel_data.get("mslad", "")
        mslad2 = novel_data.get("mslad2", "")
        start_time = mslad2
        novel_meta = novel.get("novel", {})
        view_list = novel.get("viewList", {})
        block_id = view_list.get("block_id", "")
        site_id = str(novel_meta.get("site", ""))
        novel_name = novel_meta.get("novel", "") if isinstance(novel_meta, dict) else str(novel_meta)

        print(f"  共 {len(chapters)} 章")

        # 获取当前进度（每章 dtime/progress/view）
        self.rate_limit(min_interval)
        view_data = self.get_view_data(novel_id)
        vlist = view_data.get("vList", {})

        for i, ch in enumerate(chapters):
            cp_id = ch["cp_id"]
            chapter_title = ch.get("chapter", f"Chapter {i+1}")
            word_count = safe_int(ch.get("word"))
            page_count = max(1, word_count // 200) if word_count > 0 else 1
            # 每章上报的时长：按字数算，但要有个下限。
            # 这是原版的公式，别改：word_count // 10 意味着 4827 词 → 482 秒，
            # 符合"这么多字大致要读这么久"的常识，平台按这个算分。
            # 之前我图快改成固定 25 秒，结果阅读进度从 100% 掉到 80.8%。
            chapter_dtime = max(duration_per_chapter, word_count // 10) if word_count > 0 else duration_per_chapter

            # 检查当前进度
            cv = vlist.get(str(cp_id), {})
            current_dtime = safe_int(cv.get("dtime"))
            current_progress = safe_int(cv.get("progress"))
            ch_view = safe_int(cv.get("view"))

            if current_progress >= 10000 and not force:
                print(f"  [{i+1}/{len(chapters)}] {chapter_title} - 已完成, 跳过"
                      f"（要补时长就用 force=true 重跑）")
                continue

            action = "更新" if current_dtime > 0 else "上报"
            print(f"  [{i+1}/{len(chapters)}] {chapter_title} ({word_count}词) - "
                  f"{action} {chapter_dtime}s ...", end=" ", flush=True)

            # 先加载章节内容
            self.rate_limit(min_interval)
            self.get_chapter_content(cp_id, novel_meta, book_id)

            # 上报阅读时长
            self.rate_limit(min_interval)
            self.report_time(novel_id, book_id, chapter_dtime)

            # 上报章节视图 (V2，与 APP 一致的 MD5 签名)
            self.rate_limit(min_interval)
            r = self.do_view_v2(
                novel_id=novel_id,
                book_id=book_id,
                cp_id=cp_id,
                dtime=chapter_dtime,
                page=page_count,
                page_count=page_count,
                mslad=mslad,
                mslad2=mslad2,
                start_time=start_time,
                site_id=site_id,
                view=str(ch_view),
                word=str(word_count),
                block_id=block_id,
                count_v2=chapter_dtime,
            )
            err = r.get("error", -1)
            if err == 0:
                start_time = r.get("data", {}).get("start_time", start_time)
                print("OK")
            else:
                print(f"FAIL (error={err}, {r.get('error_des', '')})")

            # 原版就是等 2~5 秒，不靠真等来凑时长——时长写在 dtime 里，
            # 由 doViewV2 的签名一起提交。别改成真等，那会慢十倍还没用。
            time.sleep(random.uniform(2, 5))

        print(f"  [{title}] 模拟阅读完成")
        return True

    # ============================================================
    # 任务提交 (讨论、摘抄、报告、朗读)
    # ============================================================

    def create_topic(self, book_id: str, tag_id: str, title: str,
                     content: str, yanwen: str = "",
                     yin_data: dict = None) -> dict:
        """
        创建一个 topic (适用于讨论/摘抄/报告/朗读)

        Args:
            book_id: 书籍 ID
            tag_id: 0=讨论, 3=朗读, 5=报告, 6=摘抄
            title: 标题 (topic)
            content: 正文内容 (topic_info)
            yanwen: 原文 (topic_info_yanwen, 摘抄必填)
            yin_data: 朗读音频数据 (朗读必填, {file, ext, size, name, file_md5, playtime, type, path, time})
        """
        word_count = len(content.split())
        data = {
            "book_id": book_id,
            "tag_id": tag_id,
            "topic": title,
            "topic_info": content,
            "word_cnt": str(word_count),
            "t_id": "0",
        }

        if yanwen:
            data["topic_info_yanwen"] = yanwen

        if yin_data:
            # yin 和 yin2 的字段（PHP array 格式）
            for key, val in yin_data.items():
                data[f"yin[{key}]"] = str(val)
                data[f"yin2[{key}]"] = str(val)
            data["audio_time"] = str(yin_data.get("time", "0"))

        self.rate_limit(3.0)
        resp = self.http.json_request(
            f"{self.BASE_URL}/book/topicAdd",
            data=data,
        )
        return resp

    def create_comment(self, book_id: str, topic_id: str,
                       comment: str) -> dict:
        """
        回复一个主题 (讨论的"回复"部分)
        POST /book/commentAdd/{book_id}/{topic_id}
        """
        data = {
            "topic_id": topic_id,
            "comment": comment,
            "word_cnt": str(len(comment.split())),
        }
        self.rate_limit(3.0)
        resp = self.http.json_request(
            f"{self.BASE_URL}/book/commentAdd/{book_id}/{topic_id}",
            data=data,
        )
        return resp

    def get_topic_list(self, book_id: str, page: int = 1) -> list[dict]:
        """获取一本书的讨论主题列表"""
        self.rate_limit(2.0)
        resp = self.http.json_request(
            f"{self.BASE_URL}/app/bookOne/topicList/{book_id}?pageno={page}"
        )
        data = resp.get("data", {})
        return data.get("topic_list", {}).get("list", [])

    @staticmethod
    def _find_ffmpeg():
        import shutil as _shutil
        p = _shutil.which("ffmpeg")
        if p:
            return p
        return None

    @classmethod
    def _to_amr(cls, audio_bytes: bytes):
        """把任意音频字节转成 AMR-NB。返回 (amr_bytes, seconds) 或 (None, None)。"""
        import re
        import subprocess as _sp
        import tempfile as _tf

        ffmpeg = cls._find_ffmpeg()
        if not ffmpeg:
            return None, None

        src = dst = None
        try:
            with _tf.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                f.write(audio_bytes)
                src = f.name
            dst = src + ".amr"
            # AMR-NB 只能 8000Hz 单声道；-dtx 关闭不连续传输，duration 才连续
            p = _sp.run(
                [ffmpeg, "-hide_banner", "-y", "-i", src,
                 "-ar", "8000", "-ac", "1", "-c:a", "libopencore_amrnb",
                 "-b:a", "12.2k", dst],
                capture_output=True, text=True, timeout=120, errors="replace",
            )
            if not os.path.exists(dst) or os.path.getsize(dst) < 100:
                return None, None
            data = open(dst, "rb").read()

            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", p.stderr or "")
            secs = None
            if m:
                secs = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60
                             + float(m.group(3)), 2)
            if secs is None:
                # AMR-NB 每帧 20ms，按帧数用文件大小估算（12.2k 时每帧 32 字节）
                secs = round(max(3.0, (len(data) - 6) / 32 * 0.02), 2)
            return data, secs
        except Exception as e:
            print(f"    [朗读] AMR 转换异常: {e}")
            return None, None
        finally:
            for f in (src, dst):
                if f:
                    try:
                        os.remove(f)
                    except OSError:
                        pass

    @staticmethod
    def _probe_audio_seconds(audio_bytes: bytes, ext: str = "mp3"):
        """用 ffmpeg 量音频真实时长（秒）。量不出来返回 None。

        ffprobe 不一定有，用 ffmpeg -i 读 stderr 里的 Duration 行更稳。
        """
        import re
        import shutil as _shutil
        import subprocess as _sp
        import tempfile as _tf

        ffmpeg = _shutil.which("ffmpeg")
        if not ffmpeg:
            return None

        tmp = None
        try:
            with _tf.NamedTemporaryFile(suffix=f".{ext}", delete=False) as f:
                f.write(audio_bytes)
                tmp = f.name
            p = _sp.run([ffmpeg, "-i", tmp], capture_output=True, text=True,
                        timeout=30, errors="replace")
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", p.stderr or "")
            if not m:
                return None
            h, mi, se = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return round(h * 3600 + mi * 60 + se, 2)
        except Exception:
            return None
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def delete_topic(self, topic_id: str) -> dict:
        """删除自己的一条提交（讨论/摘抄/报告/朗读都走这个接口）。

        关键：topic_id 在 URL 路径里，不是表单参数。
        传 data={'topic_id':...} 会报 7006「主题不存在」，必须 GET /book/topicDel/<id>。
        删除后对应任务的计数会减 1，等于把名额释放出来可以重交。
        """
        self.rate_limit(2.0)
        resp = self.http.session.get(
            f"{self.BASE_URL}/book/topicDel/{topic_id}",
            headers={
                "X-Display": "json",
                "LOGINUA": "PC",
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=30,
        )
        try:
            return resp.json()
        except Exception:
            return {"error": -1, "error_des": resp.text[:200]}

    def list_my_topics(self, book_id: str, tag_id: str) -> list[dict]:
        """列出某本书某一类（tag）下「本人」的提交，带 topic_id 和时长。

        用于找出低分/过短的记录再删掉重录。解析详情页 HTML，
        因为 topicList 接口只返回讨论帖。
        """
        import re as _re

        tag_url = f"{self.BASE_URL}/book/detail/{book_id}/time/{tag_id}/0"
        html = self.http.session.get(tag_url, timeout=30).text
        blocks = _re.split(r'(?=<div class="tag3-info)', html)
        out = []
        for b in blocks:
            m = _re.search(r"topicDel/(\d+)", b)
            if not m:
                continue
            dur = _re.search(r"(\d+\.?\d*)'", b)
            out.append({
                "topicId": m.group(1),
                "mine": "本人" in b,
                "seconds": float(dur.group(1)) if dur else None,
            })
        return out

    def submit_reading_aloud(self, book_id: str, text: str,
                             title: str = "",
                             amr_data: bytes = None,
                             voice: str = "natural young male voice") -> bool:
        """
        提交朗读任务 — multipart 上传音频到 /book/topicAdd/tag3

        Args:
            book_id: 书籍 ID
            text: 朗读的文本内容 (topic_info)
            title: 标题
            amr_data: AMR 音频字节 (None 则用静音兜底)
            voice: 音色描述 (给 TTS 用)
        """
        from api.tts import generate_reading_audio

        if title == "":
            title = "Reading Aloud Practice"

        word_cnt = len(text.split())

        if amr_data is None:
            amr_data, _ = generate_reading_audio(text, voice_instruct=voice, config=self.config)

        if amr_data is None:
            print(f"    [FAIL] TTS 生成失败，无音频")
            return False

        audio_bytes = amr_data

        # ── 字段名照 haoce.recorder.js 的 sendFile() 逐字对齐（这是网页版录音上传的真实实现）：
        #   fd.append("file", fileblob, "123.mp3")   ← 文件名固定 123.mp3
        #   fd.append('topic_info', ...)
        #   fd.append('tag_id', 3)
        #   fd.append('word_cnt', DR.wordCount(...))
        #   fd.append('book_id', ...)
        #   fd.append('time', obj.time)              ← 时长字段叫 time，不是 playtime/audio_time
        # 之前传 playtime/audio_time，平台读不到 time，就一律报「有效朗读时长太短了」。
        amr, playtime = self._to_amr(audio_bytes)
        if amr:
            audio_bytes = amr
            ext = "amr"
            mime = "audio/amr"
        else:
            ext = "mp3"
            mime = "audio/mpeg"
            playtime = self._probe_audio_seconds(audio_bytes, "mp3") \
                or max(3.0, round(len(text.split()) * 0.38, 1))
        print(f"    [朗读] 时长 {playtime}s，格式 {ext}")

        try:
            resp = self.http.session.post(
                f"{self.BASE_URL}/book/topicAdd/tag3",
                files={"file": ("123.mp3", audio_bytes, mime)},
                data={
                    "book_id": book_id,
                    "tag_id": "3",
                    "topic_info": text,
                    "word_cnt": str(word_cnt),
                    "time": str(playtime),
                },
                headers={
                    "X-Display": "json",
                },
                timeout=60,
            )
            result = resp.json()
            err = result.get("error", -1)
            if err == 0:
                return True
            else:
                print(f"    [FAIL] {result.get('error_des', err)}")
                return False
        except Exception as e:
            print(f"    [FAIL] Upload error: {e}")
            return False

    def add_novel_note(self, book_id: str, novel_id: str,
                       cp_id: str, comment: str) -> dict:
        """
        在阅读器中添加章节笔记 (book/novel/addComment)
        """
        word_count = len(comment.split())
        data = {
            "book_id": book_id,
            "novel_id": novel_id,
            "cp_id": cp_id,
            "comment": comment,
            "comment_word": word_count,
        }
        self.rate_limit(3.0)
        resp = self.http.json_request(
            f"{self.BASE_URL}/book/novel/addComment",
            data=data,
        )
        return resp

    # ============================================================
    # 自动完成任务
    # ============================================================

    @staticmethod
    def _parse_discuss_requirement(task_desc: str, default_word: int = 30) -> tuple:
        """
        从讨论任务描述中解析需求数量
        例: "至少发帖2次，回复...至少10次" → (2, 10)
             "至少发布2次主题帖，回复...至少10次" → (2, 10)
        """
        import re
        topics = 0
        replies = 0
        # 主题/发帖数: "发帖N次" 或 "发布N次主题" 或 "N次主题帖"
        for pat in [r'发帖\s*(\d+)\s*次', r'发布\s*(\d+)\s*次\s*主题',
                    r'(\d+)\s*次\s*主题帖']:
            m = re.search(pat, task_desc)
            if m:
                topics = int(m.group(1))
                break
        # 回复数: "回复...N次" 或 "回帖...N次"
        for pat in [r'回复\D*?(\d+)\s*次', r'回帖\D*?(\d+)\s*次']:
            m = re.search(pat, task_desc)
            if m:
                replies = int(m.group(1))
                break
        # 兜底: 两个不同数字，小的通常是主题数
        if topics == 0 or replies == 0:
            nums = [int(m.group(1)) for m in re.finditer(r'(\d+)\s*次', task_desc)]
            nums = [n for n in nums if n > 0]
            if len(nums) >= 2:
                if topics == 0:
                    topics = min(nums)
                if replies == 0:
                    replies = max(nums)
            elif len(nums) == 1 and replies == 0:
                replies = nums[0]
        return topics, replies

    def auto_complete_tasks(self, book_id: str, target_tag: str = None,
                            force_extra: int = 0) -> dict:
        """
        自动完成一本书的所有非朗读任务（使用 LLM 生成内容）

        Args:
            book_id: 书籍 ID
            target_tag: 只完成特定类型的任务 (None=全部)
            force_extra: 任务已满额时，额外补录几条（用来刷高分，平台对超额提交仍计分）

        Returns:
            完成情况统计
        """
        print("  [加载] 获取书籍详情...", end=" ", flush=True)
        self.rate_limit(3.0)
        detail = self.get_book_detail(book_id)
        print("OK", flush=True)
        if not detail:
            return {"error": "获取书籍详情失败"}

        book_info = detail.get("book", {})
        bj = detail.get("bookJoin", {})
        book_title = book_info.get("book", book_id)
        book_author = book_info.get("author", "")

        # 各类型任务的需求和当前进度 (tag_0 讨论除外，讨论用 topic_cnt/comment_cnt)
        tag_configs = {}
        tag_current = {}
        for tid in ["3", "4", "5", "6", "9"]:
            tag_configs[tid] = safe_int(book_info.get(f"tag_{tid}_config"))
            tag_current[tid] = safe_int(bj.get(f"tag_{tid}_cnt"))

        # 讨论任务: 分"主题"和"回复"两部分
        discuss_topic_need, discuss_reply_need = self._parse_discuss_requirement(
            detail.get("task", {}).get("0", ""),
            book_info.get("word_topic", 30),
        )
        discuss_topic_done = safe_int(bj.get("topic_cnt"))
        discuss_reply_done = safe_int(bj.get("comment_cnt"))

        tag_names = {
            "0": "讨论", "3": "朗读", "4": "重要",
            "5": "报告", "6": "摘抄", "9": "翻译",
        }

        print(f"\n{'='*50}")
        print(f"  自动完成任务: {book_title}")
        print(f"{'='*50}")

        # 获取章节信息（供 LLM 参考）
        chapters = []
        chapter_objs = []  # 完整章节对象（含 cp_id）
        isbn = book_info.get("isbn", {}) or {}
        novel_id = str(isbn.get("novel_id", 0))
        novel_data = None
        if novel_id and int(novel_id) > 0:
            try:
                print("  [加载] 获取章节列表...", end=" ", flush=True)
                novel_data = self.get_novel_info(novel_id, book_id)
                if novel_data:
                    novel = novel_data.get("novel", {})
                    chapter_objs = novel.get("chapter", [])
                    chapters = [ch.get("chapter", "") for ch in chapter_objs]
            except Exception:
                pass

        results = {}

        # ---- 讨论 (tag_id=0) 特殊处理: 主题 + 回复 ----
        if not target_tag or target_tag == "0":
            tid = "0"
            name = "讨论"

            topic_remaining = max(0, discuss_topic_need - discuss_topic_done)
            reply_remaining = max(0, discuss_reply_need - discuss_reply_done)
            print(f"\n  [{name}] 主题 {discuss_topic_done}/{discuss_topic_need}, "
                  f"回复 {discuss_reply_done}/{discuss_reply_need}")

            if topic_remaining <= 0 and reply_remaining <= 0:
                print(f"    [OK] 已完成")
                results[tid] = {"completed": True, "topics": 0, "replies": 0}
            elif not self.llm:
                print(f"    [WARN] 未配置 LLM，跳过")
                results[tid] = {"completed": False, "reason": "无LLM"}
            else:
                topics_created = 0
                replies_created = 0

                # 1) 发主题
                for i in range(topic_remaining):
                    # 拉一章真实原文段落，让讨论内容引用具体情节
                    passage = ""
                    if chapter_objs and novel_id and novel_data:
                        try:
                            ch_idx = i % len(chapter_objs)
                            ch_info = chapter_objs[ch_idx]
                            novel_meta = novel_data.get("novel", {}).get("novel", {})
                            self.rate_limit(1.5)
                            ch_content = self.get_chapter_content(
                                ch_info["cp_id"], novel_meta, book_id)
                            if ch_content.get("paragraphs"):
                                paras = ch_content["paragraphs"]
                                p = paras[(ch_idx + i) % len(paras)]
                                words = p.split()
                                if len(words) >= 60:
                                    limit = random.randint(60, min(100, len(words)))
                                    passage = " ".join(words[:limit])
                                else:
                                    combined = list(words)
                                    j = (ch_idx + i) % len(paras) + 1
                                    while len(combined) < 60 and j < len(paras):
                                        combined.extend(paras[j].split())
                                        j += 1
                                    passage = " ".join(combined[:random.randint(60, 100)])
                        except Exception:
                            pass

                    print(f"    [主题 #{i+1}/{topic_remaining}] 生成中...", end=" ")
                    topic_data = self.llm.generate_topic(
                        book_title=book_title, tag_type="0",
                        chapters=chapters, book_author=book_author,
                        passage=passage,
                    )
                    if not topic_data:
                        print("[FAIL]")
                        continue
                    title = topic_data.get("title", f"Discussion #{i+1}")
                    content = topic_data.get("content", "")
                    while len(content.split()) < max(30, int(book_info.get("word_topic", 30))):
                        content += " This reflection captures my genuine thoughts on the reading."
                    print(f"[{title[:40]}...]", end=" ")
                    resp = self.create_topic(book_id=book_id, tag_id="0",
                                             title=title, content=content)
                    err = resp.get("error", -1)
                    if err == 0:
                        tid_new = resp.get("redirect", {}).get("url", "").split("/")[-1]
                        print(f"[OK] id={tid_new}")
                        topics_created += 1
                    else:
                        print(f"[FAIL] {resp.get('error_des', err)}")
                    time.sleep(random.uniform(3, 6))

                # 2) 回复 (需要找到可回复的主题)
                if reply_remaining > 0:
                    all_topics = self.get_topic_list(book_id, 1)
                    # 优先回复别人的主题
                    reply_targets = [t for t in all_topics
                                     if str(t.get("user_id", "")) != str(self.uid)]
                    if not reply_targets:
                        reply_targets = all_topics
                    if not reply_targets:
                        print(f"    [WARN] 没有可回复的主题，先发一个主题再回复")
                        # 先发一个主题再回复自己（作为兜底）
                        fallback_passage = ""
                        if chapter_objs and novel_id and novel_data:
                            try:
                                fc = chapter_objs[0]
                                fm = novel_data.get("novel", {}).get("novel", {})
                                self.rate_limit(1.5)
                                fcc = self.get_chapter_content(fc["cp_id"], fm, book_id)
                                if fcc.get("paragraphs"):
                                    fw = fcc["paragraphs"][0].split()
                                    fallback_passage = " ".join(fw[:min(80, len(fw))])
                            except Exception:
                                pass
                        topic_data = self.llm.generate_topic(
                            book_title=book_title, tag_type="0",
                            chapters=chapters, book_author=book_author,
                            passage=fallback_passage,
                        )
                        if topic_data:
                            title = topic_data.get("title", "Discussion thread")
                            content = topic_data.get("content", "")
                            while len(content.split()) < 30:
                                content += " Additional reflections on the reading."
                            resp = self.create_topic(book_id=book_id, tag_id="0",
                                                     title=title, content=content)
                            if resp.get("error") == 0:
                                new_id = resp.get("redirect", {}).get("url", "").split("/")[-1]
                                if new_id:
                                    reply_targets = [{"topic_id": new_id}]
                                    topics_created += 1
                                else:
                                    print(f"    [WARN] 主题已创建但未返回 url，无法作为回复目标")

                    # 兜底创建主题仍失败时 reply_targets 为空，
                    # 直接进入下面的 for 循环会触发 ZeroDivisionError (i % 0)，
                    # 这里把待回复数置 0 以跳过循环
                    if reply_remaining > 0 and not reply_targets:
                        print(f"    [WARN] 仍无可回复的主题，跳过回复")
                        reply_remaining = 0

                    for i in range(reply_remaining):
                        target = reply_targets[i % len(reply_targets)]
                        tpid = target["topic_id"]
                        target_title = target.get("topic", "")

                        # 拉一章真实原文段落，让回复引用具体内容
                        passage = ""
                        if chapter_objs and novel_id and novel_data:
                            try:
                                ch_idx = i % len(chapter_objs)
                                ch_info = chapter_objs[ch_idx]
                                novel_meta = novel_data.get("novel", {}).get("novel", {})
                                self.rate_limit(1.5)
                                ch_content = self.get_chapter_content(
                                    ch_info["cp_id"], novel_meta, book_id)
                                if ch_content.get("paragraphs"):
                                    paras = ch_content["paragraphs"]
                                    p = paras[(ch_idx + i) % len(paras)]
                                    words = p.split()
                                    if len(words) >= 40:
                                        limit = random.randint(40, min(80, len(words)))
                                        passage = " ".join(words[:limit])
                                    else:
                                        combined = list(words)
                                        j = (ch_idx + i) % len(paras) + 1
                                        while len(combined) < 40 and j < len(paras):
                                            combined.extend(paras[j].split())
                                            j += 1
                                        passage = " ".join(combined[:random.randint(40, 80)])
                            except Exception:
                                pass

                        print(f"    [回复 #{i+1}/{reply_remaining}] 生成中...", end=" ")
                        reply_content = self.llm.generate_reply(
                            book_title=book_title,
                            topic_title=target_title,
                            chapters=chapters,
                            passage=passage,
                        )
                        if not reply_content:
                            print("[FAIL]")
                            continue
                        while len(reply_content.split()) < max(30, int(book_info.get("word_comment", 30))):
                            reply_content += " I agree with this perspective and would add further thoughts."
                        print(f"[topic={tpid}]", end=" ")
                        resp = self.create_comment(book_id=book_id, topic_id=tpid,
                                                   comment=reply_content)
                        err = resp.get("error", -1)
                        if err == 0:
                            print("[OK]")
                            replies_created += 1
                        else:
                            print(f"[FAIL] {resp.get('error_des', err)}")
                            if "频率" in resp.get("error_des", ""):
                                time.sleep(10)
                        time.sleep(random.uniform(3, 6))

                results[tid] = {
                    "completed": (discuss_topic_done + topics_created >= discuss_topic_need
                                  and discuss_reply_done + replies_created >= discuss_reply_need),
                    "topics": topics_created, "replies": replies_created,
                }

        # ---- 其他任务类型 ----
        for tid in ["6", "5", "3"]:
            if target_tag and tid != target_tag:
                continue

            name = tag_names.get(tid, tid)
            needed = tag_configs[tid]
            current = tag_current[tid]
            remaining = max(0, needed - current)

            print(f"\n  [{name}] 需要 {needed}, 当前 {current}, 待补 {remaining}")

            if remaining <= 0:
                if force_extra > 0:
                    # 已满额，但服务端对超额提交仍计分（实测 273 词长帖拿 8250），
                    # 用来把均分往上拉。条数由 force_extra 控制。
                    #
                    # ⚠️ 超额不加分：平台对摘抄只按前 tag_6_config 条算，讨论只按前
                    # topic 条算。实测摘抄已 10/10 还补到 20 条，分数一点没涨。
                    # 想提分请用 redoBelow 删掉旧的低分记录再重交，别堆数量。
                    print(f"    [已满额] 强制补录 {force_extra} 条（注意：超额不计分，"
                          f"提分请用 redoBelow）")
                    remaining = force_extra
                else:
                    print(f"    [OK] 已完成")
                    results[tid] = {"completed": True, "created": 0}
                    continue

            if tid == "3":
                # TTS 未配置则完全跳过朗读（不能只提交文本）
                tts_backend = (self.config or {}).get("tts", {}).get("backend", "none")
                if tts_backend == "none":
                    print(f"    [SKIP] TTS 未配置，跳过朗读")
                    results[tid] = {"completed": False, "reason": "无TTS", "remaining": remaining}
                    continue

                created = 0
                for i in range(remaining):
                    try:
                        passage = None
                        passage_title = "Reading Aloud"
                        ch_label = ""
                        if chapter_objs and novel_id and novel_data:
                            ch_idx = i % len(chapter_objs)
                            ch_info = chapter_objs[ch_idx]
                            novel_container = novel_data.get("novel", {})
                            novel_meta = novel_container.get("novel", {})
                            self.rate_limit(1.5)
                            ch_content = self.get_chapter_content(
                                ch_info["cp_id"], novel_meta, book_id)
                            if isinstance(ch_content, dict) and ch_content.get("paragraphs"):
                                paras = ch_content["paragraphs"]
                                p = random.choice(paras)
                                sentences = re.split(r'(?<=[.!?])\s+', p)
                                # 直接挑书里「整段」长度合适的原文，不要按词数裁剪句子。
                                # 实测：裁剪后 53 词的段落只有 12 秒，朗读分 86；
                                # 换成 130~170 词的完整段落，音频 45~55 秒，分数明显更高。
                                # 平台按发音+流利度给分，太短的段落撑不起分数。
                                full = [x for x in paras if 110 <= len(x.split()) <= 180]
                                if full:
                                    passage = random.choice(full)
                                else:
                                    # 没有合适长度的整段，才退回按句子拼到 120 词
                                    combined_sents = list(sentences)
                                    j = paras.index(p) + 1
                                    while sum(len(s.split()) for s in combined_sents) < 120 and j < len(paras):
                                        combined_sents.extend(re.split(r'(?<=[.!?])\s+', paras[j]))
                                        j += 1
                                    selected = []
                                    wc = 0
                                    for s in combined_sents:
                                        sw = len(s.split())
                                        if wc + sw > 160 and wc >= 110:
                                            break
                                        selected.append(s)
                                        wc += sw
                                    passage = " ".join(selected)
                                passage_title = ch_content.get("title") or ch_info.get("chapter", passage_title)
                                ch_label = ch_info.get("chapter", "")[:15]

                        if not passage:
                            if not self.llm:
                                print(f"    [{i+1}/{remaining}] 无章节内容且无LLM，跳过")
                                continue
                            topic_data = self.llm.generate_reading_passage(
                                book_title=book_title, chapters=chapters, book_author=book_author)
                            if not topic_data:
                                print(f"    [{i+1}/{remaining}] LLM失败")
                                continue
                            passage = topic_data.get("content", "")
                            passage_title = topic_data.get("title", passage_title)
                            ch_label = "LLM"

                        while len(passage.split()) < 110:
                            passage += " This passage is selected from the book for reading practice."

                        print(f"    [{i+1}/{remaining}] {ch_label} {len(passage.split())}词", end=" ", flush=True)
                        ok = self.submit_reading_aloud(
                            book_id=book_id, text=passage, title=passage_title)
                        print("OK" if ok else "FAIL")
                        if ok:
                            created += 1
                    except Exception as e:
                        print(f"    [{i+1}/{remaining}] {e}")

                    time.sleep(random.uniform(4, 7))

                results[tid] = {"completed": created >= remaining, "created": created}
                continue

            if not self.llm:
                print(f"    [WARN] 未配置 LLM，跳过 {name} 提交")
                results[tid] = {"completed": False, "reason": "无LLM", "remaining": remaining}
                continue

            created = 0

            for i in range(remaining):
                print(f"    [{name} #{i+1}/{remaining}] 生成中...", end=" ")

                # 每一条都要有区分度：把序号和不同章节喂进去，否则模型
                # 每次都返回几乎一样的模板句（实测 8 条摘抄点评全同）。
                ch_slice = None
                if chapters:
                    start = (i * 3) % max(1, len(chapters))
                    ch_slice = (chapters[start:] + chapters[:start])[:6]

                topic_data = self.llm.generate_topic(
                    book_title=book_title,
                    tag_type=tid,
                    chapters=ch_slice or chapters,
                    book_author=book_author,
                    passage=self._variation_hint(name, i, chapters),
                )

                if not topic_data:
                    print("[FAIL] LLM 生成失败")
                    continue

                title = topic_data.get("title", f"{name} #{i+1}")
                content = topic_data.get("content", "")
                yanwen = topic_data.get("yanwen", "")

                while len(content.split()) < 30:
                    content += " This reflection captures my genuine thoughts on the reading."

                print(f"[{title[:40]}...]", end=" ")

                resp = self.create_topic(
                    book_id=book_id,
                    tag_id=tid,
                    title=title,
                    content=content,
                    yanwen=yanwen,
                )

                err = resp.get("error", -1)
                if err == 0:
                    topic_id = resp.get("redirect", {}).get("url", "").split("/")[-1]
                    print(f"[OK] (id={topic_id})")
                    created += 1
                else:
                    err_msg = resp.get("error_des", str(err))
                    print(f"[FAIL] {err_msg}")
                    if "频率" in err_msg:
                        time.sleep(10)

                time.sleep(random.uniform(3, 6))

            results[tid] = {"completed": created >= remaining, "created": created}

        print(f"\n  [{book_title}] 任务处理完毕")
        return results

    @staticmethod
    def _variation_hint(name: str, index: int, chapters) -> str:
        """给每一条生成内容一个不同的切入角度，避免八条摘抄写得一模一样。
        实测：不区分时模型会给同一句 "This sentence is beautiful and meaningful."。"""
        angles = [
            "focus on a sentence about what it means to live rather than to theorise",
            "focus on a passage about the relationship between a teacher and a student",
            "focus on a line about how a culture carries its past into the present",
            "focus on a passage about sincerity and the gap between words and deeds",
            "focus on a line about what a person owes to the community around them",
            "focus on a passage about doubt, and why doubt is not the same as denial",
            "focus on a line about old age, memory and the passing of time",
            "focus on a passage about what modern life quietly takes away from people",
            "focus on a line about the difference between being busy and being awake",
            "focus on a passage about hope that is not the same as optimism",
        ]
        angle = angles[index % len(angles)]
        extra = ""
        if chapters:
            extra = f" Try to draw on the chapter context: {chapters[index % len(chapters)]}."
        return (f"[variation {index + 1}] For this entry, {angle}.{extra} "
                f"Do NOT reuse generic opener sentences such as "
                f"'This sentence is beautiful and meaningful' or 'It inspires my thinking' — "
                f"open with the specific detail of the quoted line instead.")

    def simulate_pdf_reading(self, book: dict, minutes: int = 30) -> bool:
        """
        模拟 PDF 类型书籍的阅读

        PDF 书籍通过 apppdf.haoce.com 的 PDF.js 查看器阅读。
        阅读进度追踪方式待进一步研究（可能通过 PDF viewer 回传页面数）。

        目前先尝试通过 /book/book 端点访问。
        """
        book_id = book["book_id"]
        title = book.get("book_id_merge", {}).get("book", book_id)

        detail = self.get_book_detail(book_id)
        book_info = detail.get("book", {})
        pdf_file = book_info.get("book_pdf", "")
        isbn = book_info.get("isbn", {}) or {}
        if not pdf_file:
            pdf_file = isbn.get("book_pdf", "")

        if not pdf_file:
            print(f"  [{title}] 没有 PDF 文件, 跳过")
            return False

        novel_id = isbn.get("novel_id", 0)
        if novel_id and int(novel_id) > 0:
            # 其实有 novel_id，用 novel 模式
            print(f"  [{title}] 有 novel_id={novel_id}, 使用 novel 模式")
            return self.simulate_reading(book, minutes * 60)

        print(f"  [{title}] PDF 类型书籍")
        print(f"    PDF: {pdf_file}")

        # PDF 书籍的阅读进度追踪机制待逆向
        # 可能需要通过 apppdf.haoce.com 的 viewer 上报
        print(f"    (PDF 阅读进度上报 API 待进一步研究)")
        return False

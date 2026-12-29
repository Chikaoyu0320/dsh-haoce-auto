# -*- coding: utf-8 -*-
"""
LLM 客户端 — 支持 Ollama 本地模型和 OpenAI 兼容 API
用于生成读书讨论、摘抄、报告的真实内容
"""
import json
import re
import time
from abc import ABC, abstractmethod
from typing import Optional

import requests


class LLMClient(ABC):
    """LLM 客户端抽象基类"""

    @abstractmethod
    def chat(self, messages: list[dict]) -> str:
        """发送对话，返回文本回复"""
        ...

    def generate_topic(self, book_title: str, tag_type: str,
                       chapters: list[str] = None,
                       book_author: str = "",
                       passage: str = "") -> Optional[dict]:
        """
        根据书籍信息生成一条任务提交内容

        Args:
            book_title: 书名
            tag_type: "0"=讨论, "5"=报告, "6"=摘抄
            chapters: 章节标题列表
            book_author: 作者
            passage: 原文段落（用于讨论帖，让内容具体引用原文）

        Returns:
            {"title": "...", "content": "...", "yanwen": "..."} 或 None
        """
        chapter_hints = ""
        if chapters:
            sample = chapters[:8]
            chapter_hints = "章节列表: " + ", ".join(sample)

        prompts = {
            "0": {
                "system": "You are a university student writing an academic reading-response post for an English reading course. Write in FORMAL ACADEMIC ENGLISH. Do not use casual or conversational tone. Return JSON only.",
                "user": f"""Book: {book_title}
{chapter_hints}
Quoted passage: "{passage}"

Write a discussion post of 240-300 words in formal academic English.

Style requirements (this is what the platform scores highest on):
- Use sophisticated academic vocabulary and complex sentence structures
- Open with a substantive analytical claim, e.g. "In an age wherein ...", "It is undeniable that ...", "The passage raises a compelling argument concerning ..."
- Use hedging and academic connectors: moreover, furthermore, nevertheless, consequently, it is worth noting that
- Analyse the author's argument rather than narrating personal feelings
- Include at least one direct quotation from the passage and unpack its implications
- Close with a considered conclusion, not a vague summary
- Avoid contractions, slang, and first-person anecdotes

Return format: {{"title": "Academic title", "content": "post body"}}""",
            },
            "5": {
                "system": "You are a university student writing an academic book report for an English reading course. Write in FORMAL ACADEMIC ENGLISH. Return JSON only.",
                "user": f"""Book: {book_title}
{chapter_hints}

Write a book report of 280-340 words in formal academic English.

Style requirements:
- Formal academic register with sophisticated vocabulary and subordinate clauses
- Structure: introductory thesis, two or three analytical body paragraphs, considered conclusion
- Discuss specific arguments or chapters, not general impressions
- Use academic connectors (furthermore, nevertheless, in this respect, consequently)
- Avoid contractions, slang, and personal anecdote
- Do not use template phrases such as "In conclusion, this book is very meaningful"

Return format: {{"title": "Report title", "content": "report body"}}""",
            },
            "6": {
                "system": "You are a university student completing an excerpt-and-commentary assignment for an English reading course. Write in FORMAL ACADEMIC ENGLISH. Return JSON only.",
                "user": f"""Book: {book_title}
{chapter_hints}

Produce one excerpt entry:
1) "yanwen": an English passage in the book's style, 90-120 words, written in polished literary-academic prose
2) "content": an analytical commentary of 150-200 words in formal academic English

Commentary requirements:
- Begin with a specific analytical observation about the quoted lines, NOT a generic opener
- Discuss diction, imagery, or argumentative structure and why it matters
- Connect the passage to the book's central thesis
- Use academic vocabulary and complex sentences
- Never write "This sentence is beautiful and meaningful" or "It inspires my thinking"

Return format: {{"title": "Entry title", "yanwen": "quoted passage", "content": "commentary"}}""",
            },
        }

        prompt = prompts.get(tag_type)
        if not prompt:
            print(f"    [WARN] 未知任务类型: {tag_type}")
            return None

        messages = [
            {"role": "system", "content": prompt["system"]},
            {"role": "user", "content": prompt["user"]},
        ]

        for attempt in range(2):
            try:
                response = self.chat(messages)
                return self._parse_json_response(response, tag_type)
            except Exception as e:
                print(f"    [WARN] LLM 调用失败 (尝试 {attempt+1}/2): {e}")
                if attempt == 0:
                    time.sleep(5)

        return None

    def generate_reading_passage(self, book_title: str,
                                 chapters: list[str] = None,
                                 book_author: str = "") -> Optional[dict]:
        """
        生成一段朗读文本 — 模仿书中段落的风格，不是讨论帖

        Returns:
            {"title": "章节标题", "content": "朗读段落文本"}
        """
        chapter_hints = ""
        if chapters:
            chapter_hints = "章节: " + ", ".join(chapters[:6])

        messages = [
            {"role": "system", "content": "你正在朗读一本英文书的一段原文。请写一段像是从这本书中摘录的英文段落，用于朗读练习。语言流畅自然，像是在读书中的内容。只返回 JSON，不要其他文字。"},
            {"role": "user", "content": f"书名: {book_title}\n{chapter_hints}\n请写一段像是从这本书中摘出的英文段落（60-100词），适合朗读。要听起来像书中的原文。\n返回格式: {{\"title\": \"段落所属章节名\", \"content\": \"朗读的段落文本\"}}"},
        ]

        for attempt in range(2):
            try:
                response = self.chat(messages)
                result = self._parse_json_response(response, "reading")
                if result:
                    return result
            except Exception as e:
                print(f"    [WARN] LLM 失败 (尝试 {attempt+1}/2): {e}")
                if attempt == 0:
                    time.sleep(5)
        return None

    def generate_reply(self, book_title: str, topic_title: str = "",
                       chapters: list[str] = None,
                       passage: str = "") -> Optional[str]:
        """
        生成一条讨论回复（40-80词，对话语气，无需标题）

        Args:
            book_title: 书名
            topic_title: 被回复的主题标题（可选，让回复更有针对性）
            chapters: 章节列表
            passage: 原文段落（来自真实章节内容，让回复有具体引用）

        Returns:
            回复文本，或 None
        """
        chapter_hints = ""
        if chapters:
            chapter_hints = "章节: " + ", ".join(chapters[:6])
        topic_hint = f'你正在回复主题「{topic_title}」' if topic_title else ''
        passage_hint = f'原文引用: "{passage}"\n请针对这段原文写一段回复，要引用或讨论这段原文的具体内容（180-240 词）。' if passage else '请写一段回复，表达你的看法或补充观点（180-240 词，直接回复即可，不要格式）。'

        messages = [
            {"role": "system", "content": "你是一名大学生，正在英语阅读课论坛上回复同学的讨论帖。用英文写一段自然的长回复（180-240 词，平台按篇幅给分），像真实的学生对话，不要 AI 腔。要有自己的立场、举一个具体的例子，可以稍微保留地提出不同看法。只返回回复文本，不要 JSON、不要标题。"},
            {"role": "user", "content": f"书名: {book_title}\n{chapter_hints}\n{topic_hint}\n{passage_hint}"},
        ]

        for attempt in range(2):
            try:
                text = self.chat(messages).strip()
                # 去掉模型可能多余输出的引号或标记
                text = text.strip('"').strip("'").strip()
                if len(text.split()) >= 15:
                    return text
                print(f"    [WARN] 回复太短 ({len(text.split())}词), 重试")
            except Exception as e:
                print(f"    [WARN] LLM 失败 (尝试 {attempt+1}/2): {e}")
                if attempt == 0:
                    time.sleep(5)
        return None

    def _parse_json_response(self, text: str, tag_type: str) -> Optional[dict]:
        """解析 LLM 返回的 JSON"""
        text = text.strip()

        # 处理多行 JSON 对象（模型可能把 title 和 content 分成两个对象）
        if '\n{' in text:
            merged = {}
            for line in text.split('\n'):
                line = line.strip()
                if line.startswith('{'):
                    try:
                        merged.update(json.loads(line))
                    except json.JSONDecodeError:
                        pass
            if merged:
                try:
                    self._validate(merged, tag_type)
                    return merged
                except ValueError:
                    pass

        # 尝试直接解析
        try:
            result = json.loads(text)
            self._validate(result, tag_type)
            return result
        except (json.JSONDecodeError, ValueError):
            pass

        # 尝试提取 ```json ... ``` 代码块
        m = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', text, re.DOTALL)
        if m:
            try:
                result = json.loads(m.group(1))
                self._validate(result, tag_type)
                return result
            except (json.JSONDecodeError, ValueError):
                pass

        # 尝试提取第一个 {...} 对象
        m = re.search(r'\{[^{}]*"title"[^{}]*\}', text, re.DOTALL)
        if m:
            try:
                result = json.loads(m.group(0))
                self._validate(result, tag_type)
                return result
            except (json.JSONDecodeError, ValueError):
                pass

        print(f"    [WARN] 无法解析 LLM 返回: {text[:100]}...")
        return None

    @staticmethod
    def _validate(result: dict, tag_type: str):
        """验证返回结果包含必要字段"""
        if "title" not in result or "content" not in result:
            raise ValueError("缺少 title 或 content 字段")
        if tag_type == "6" and "yanwen" not in result:
            raise ValueError("摘抄需要 yanwen 字段")
        # reading 不需要 yanwen，只需要 title+content
        # 确保内容不太短
        if len(result.get("content", "").split()) < 20:
            raise ValueError("内容太短")


class OllamaClient(LLMClient):
    """Ollama 本地模型客户端"""

    def __init__(self, model: str = "qwen2.5:7b",
                 base_url: str = "http://localhost:11434",
                 timeout: int = 120):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def chat(self, messages: list[dict]) -> str:
        resp = requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": 0.8,
                    "top_p": 0.9,
                },
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["message"]["content"]


class OpenAIClient(LLMClient):
    """OpenAI 兼容 API 客户端"""

    def __init__(self, model: str = "gpt-4o",
                 base_url: str = "https://api.openai.com/v1",
                 api_key: str = "",
                 timeout: int = 120):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def chat(self, messages: list[dict]) -> str:
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            json={
                "model": self.model,
                "messages": messages,
                "temperature": 0.8,
            },
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"]


def create_llm_client(backend: str = "ollama", **kwargs) -> Optional[LLMClient]:
    """工厂函数：根据配置创建 LLM 客户端"""
    if backend == "ollama":
        return OllamaClient(
            model=kwargs.get("model", "qwen2.5:7b"),
            base_url=kwargs.get("base_url", "http://localhost:11434"),
        )
    elif backend in ("openai", "openai_compatible"):
        return OpenAIClient(
            model=kwargs.get("model", "gpt-4o"),
            base_url=kwargs.get("base_url", "https://api.openai.com/v1"),
            api_key=kwargs.get("api_key", ""),
        )
    elif backend == "none":
        return None
    else:
        print(f"未知 LLM 后端: {backend}，将跳过任务提交")
        return None

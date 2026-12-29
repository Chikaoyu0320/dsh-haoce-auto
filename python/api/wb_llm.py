# -*- coding: utf-8 -*-
"""WorkBuddy（大陆版）LLM 客户端 —— 走 copilot.tencent.com 网关，SSE 流式。

用途：给 dsh-haoce-auto 的讨论/摘抄/报告提供内容，走 WorkBuddy 订阅额度，
不消耗 qianwenaiapi 的 token plan。

鉴权：~/.dsh/dsh-workbuddy/credentials.json 里的 WORKBUDDY_CN_TOKEN。
网关只支持 stream:true，非流式直接回 11101。
"""

import json
import os
import time
import uuid

import requests

from api.llm import LLMClient

CHAT_ENDPOINT = "https://copilot.tencent.com/v2/chat/completions"
CREED_PATH = os.path.join(
    os.path.expanduser("~"), ".dsh", "dsh-workbuddy", "credentials.json"
)


def _load_token():
    with open(CREED_PATH, encoding="utf-8") as f:
        return json.load(f)["WORKBUDDY_CN_TOKEN"]


class WorkBuddyClient(LLMClient):
    """WorkBuddy 大陆版，SSE 流式取回完整文本。"""

    def __init__(self, model: str = "deepseek-v4.1-flash", timeout: int = 180):
        self.model = model
        self.timeout = timeout
        self.token = _load_token()
        self.session_id = uuid.uuid4().hex

    def _headers(self, msg_id):
        return {
            "Authorization": "Bearer {}".format(self.token),
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            "X-Domain": "www.workbuddy.cn",
            "X-Product": "SaaS",
            "X-Product-Code": "workbuddy",
            "X-Agent-Purpose": "conversation",
            "X-Agent-Intent": "craft",
            "X-Agent-Runtime": "local-agent",
            "X-IDE-Name": "WorkBuddy",
            "X-IDE-Type": "WorkBuddy",
            "X-IDE-Version": "5.5.2",
            "User-Agent": "WorkBuddy/5.5.2 WorkBuddy/5.5.2 CLI/5.5.2",
            "X-Session-ID": self.session_id,
            "X-Model-ID": self.model,
            "X-Conversation-ID": self.session_id,
            "X-Conversation-Message-ID": msg_id,
            "X-Conversation-Request-ID": msg_id,
            "X-Request-ID": msg_id,
        }

    def chat(self, messages):
        msg_id = uuid.uuid4().hex[:32]
        body = {
            "model": self.model,
            "stream": True,
            "messages": messages,
            "temperature": 0.8,
        }
        r = requests.post(
            CHAT_ENDPOINT,
            headers=self._headers(msg_id),
            data=json.dumps(body),
            stream=True,
            timeout=self.timeout,
        )
        if r.status_code != 200:
            raise RuntimeError(
                "workbuddy HTTP {}: {}".format(r.status_code, r.text[:200])
            )

        buf = []
        last_err = None
        # 自己按 UTF-8 解字节，不信 requests 的猜测（否则 ' 变成 â\x80\x99）
        for raw in r.iter_lines(decode_unicode=False):
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace")
            if line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except Exception:
                continue
            if obj.get("code") and obj.get("code") != 0:
                last_err = obj.get("msg") or obj.get("displayMsg", {}).get("zh")
                continue
            for ch in obj.get("choices") or []:
                delta = ch.get("delta") or {}
                piece = delta.get("content")
                if piece:
                    buf.append(piece)

        text = "".join(buf).strip()
        if not text:
            raise RuntimeError("workbuddy 返回空内容 {}".format(last_err or ""))
        return text

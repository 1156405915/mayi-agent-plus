"""OpenAI/DeepSeek/Qwen 兼容模型工厂：支持多模型分工路由、`deepseek-reasoner` 思考链回传适配、流式截断硬拦截与退避重试。"""
from __future__ import annotations

import asyncio
import inspect
import re
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
from agentscope.agent import ReActAgent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, ThinkingBlock
from agentscope.model import ChatModelBase, OpenAIChatModel
from openai import APIConnectionError, APIError, LengthFinishReasonError

DEEPSEEK_V4_MAX_OUTPUT = 65536
DEFAULT_VISION_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_VISION_MODEL = "qwen3-vl-plus"


class ModelOutputTruncatedError(RuntimeError):
    """当单次模型生成触及 max_tokens 被截断时抛出，防止残缺内容写入工作区或污染记忆。"""


class IterationBudgetExceededError(RuntimeError):
    """当 ReAct 推理轮次达到上限时抛出，提示用户继续推进剩余步骤而非冒充已完成。"""


class BoundedReActAgent(ReActAgent):
    """受控轮次 ReAct 智能体：轮次耗尽时显式抛出异常而非静默生成伪完成总结。"""

    async def _summarizing(self):
        raise IterationBudgetExceededError("已达到单次推理轮次预算上限，工作区已落盘成果均完整保留，可发送“继续”推进后续步骤。")


DEEPSEEK_V4_MODELS = {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4.1-flash", "deepseek-v4-pro"}


def is_reasoning_model(model_name: str) -> bool:
    """判断目标模型是否为原生启用慢思考链（`reasoning_content`）的深度推理模型（如 `deepseek-reasoner` / R1 / QwQ）。"""
    short = (model_name or "").strip().lower().rsplit("/", 1)[-1]
    if not short:
        return False
    return bool(
        "reasoner" in short
        or short.endswith("-r1")
        or "deepseek-r1" in short
        or short.startswith(("qwq", "o1", "o3"))
        or "-thinking" in short
    )


def resolve_model_routing(config: dict[str, Any] | None) -> dict[str, Any]:
    """
    从前端/CLI 传入的 `config` 字典解析三路模型分工配置：
    1. `fast_model`：高速并发模型（主控调度、`researcher` 提炼、`author` 写稿）；
    2. `reasoning_model`：深度推理质检模型（复用主 `base_url` 与 `api_key`，供 `inspector` / `reviewer` 慢思考挑刺；留空回退 `fast_model`）；
    3. `vision`：独立多模态识图模型配置（默认对齐 `qwen3-vl-plus` 与百炼 OpenAI 兼容地址）。
    """
    cfg = config or {}
    api_key = str(cfg.get("api_key") or "").strip()
    base_url = str(cfg.get("base_url") or "https://api.deepseek.com").strip()
    fast_model = str(cfg.get("model") or "deepseek-chat").strip()
    raw_reasoning = str(cfg.get("reasoning_model") or cfg.get("reasoningModel") or "").strip()
    reasoning_model = raw_reasoning or fast_model

    vision_base_url = str(
        cfg.get("vision_base_url") or cfg.get("visionBaseUrl") or DEFAULT_VISION_BASE_URL
    ).strip()
    vision_api_key = str(cfg.get("vision_api_key") or cfg.get("visionApiKey") or "").strip()
    vision_model = str(
        cfg.get("vision_model") or cfg.get("visionModel") or DEFAULT_VISION_MODEL
    ).strip()

    return {
        "api_key": api_key,
        "base_url": base_url,
        "fast_model": fast_model,
        "reasoning_model": reasoning_model,
        "has_dedicated_reasoner": reasoning_model != fast_model or is_reasoning_model(reasoning_model),
        "vision": {
            "enabled": bool(vision_api_key),
            "base_url": vision_base_url,
            "api_key": vision_api_key,
            "model": vision_model,
        },
    }


def build_generation_kwargs(model_name: str, base_url: str, max_output_tokens: int | None = None) -> dict[str, Any]:
    """
    根据目标服务端与模型类型组装生成参数：
    - 对 `deepseek-reasoner` 等深度推理模型：保留原生思考链（绝不注入 `thinking: disabled`），并赋予 32768 大输出预算；
    - 对 `deepseek-chat` / `deepseek-flash` 等高速模型：显式关闭冗余思考链以保障并发工具调用极速稳定。
    """
    kwargs: dict[str, Any] = {}
    host = (urlparse(base_url).hostname or "").lower()
    short_name = model_name.lower().rsplit("/", 1)[-1]
    reasoning_mode = is_reasoning_model(model_name)

    if max_output_tokens is not None and int(max_output_tokens) > 0:
        kwargs["max_tokens"] = int(max_output_tokens)
    elif reasoning_mode:
        kwargs["max_tokens"] = 32768
    elif short_name in DEEPSEEK_V4_MODELS:
        kwargs["max_tokens"] = 32768
    elif "deepseek" in host or short_name.startswith("deepseek"):
        kwargs["max_tokens"] = 8192

    if not reasoning_mode and (host == "api.deepseek.com" or short_name.startswith("deepseek")):
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

    return kwargs


class ReasoningAwareOpenAIFormatter(OpenAIChatFormatter):
    """
    兼容 `deepseek-reasoner` 多轮工具调用协议的增强型 OpenAI 消息格式化器：
    1. 自动剥离 `Msg` 内的 `ThinkingBlock` 后再委托父类序列化，彻底消除 AgentScope 默认跳过 `thinking` 块的告警，同时不污染原 `memory`；
    2. 当 `include_reasoning_content=True` 时，遵循 DeepSeek 官方规范：
       - 对历史已完成用户回合（最后一条真实 `user` 消息之前）不回传旧 `reasoning_content`，节省上下文窗口；
       - 对当前用户回合内的全部 `assistant` 工具调用消息原样回传 `reasoning_content`（缺失时自动兜底补 `""`），
         彻底杜绝多步读稿审查期间触发 `HTTP 400 Missing reasoning_content`。
    """

    supported_blocks: list[type] = [*OpenAIChatFormatter.supported_blocks, ThinkingBlock]

    def __init__(
        self,
        include_reasoning_content: bool = False,
        promote_tool_result_images: bool = False,
        token_counter: Any = None,
        max_tokens: int | None = None,
    ) -> None:
        super().__init__(
            promote_tool_result_images=promote_tool_result_images,
            token_counter=token_counter,
            max_tokens=max_tokens,
        )
        self.include_reasoning_content = include_reasoning_content

    async def _format(self, msgs: list[Msg]) -> list[dict[str, Any]]:
        self.assert_list_of_msgs(msgs)

        # 定位最后一条真实用户消息下标（排除由工具图像提升伪造的 <system-info> 消息）
        last_real_user_idx = -1
        for idx, m in enumerate(msgs):
            if m.role == "user":
                txt = m.get_text_content() or ""
                if not txt.startswith("<system-info>The following are the image contents"):
                    last_real_user_idx = idx

        cleaned_msgs: list[Msg] = []
        thinking_by_tool_id: dict[str, str] = {}
        assistant_thinking_seq: list[str] = []

        for idx, m in enumerate(msgs):
            raw_blocks = m.get_content_blocks()
            thinking_parts: list[str] = []
            non_thinking_blocks: list[dict[str, Any]] = []
            first_tool_id: str | None = None

            for blk in raw_blocks:
                btype = blk.get("type")
                if btype == "thinking":
                    t_str = str(blk.get("thinking") or "")
                    if t_str:
                        thinking_parts.append(t_str)
                else:
                    if btype == "tool_use" and first_tool_id is None and blk.get("id"):
                        first_tool_id = str(blk["id"])
                    non_thinking_blocks.append(blk)

            joined_thinking = "\n".join(thinking_parts)
            if idx > last_real_user_idx and m.role == "assistant" and non_thinking_blocks:
                if first_tool_id:
                    thinking_by_tool_id[first_tool_id] = joined_thinking
                assistant_thinking_seq.append(joined_thinking)

            if not non_thinking_blocks:
                # 若整条消息仅有 thinking 块而无正文/工具块，跳过该残帧以免生成空消息
                continue

            cloned = Msg(
                name=m.name,
                content=non_thinking_blocks,
                role=m.role,
                metadata=m.metadata,
            )
            cleaned_msgs.append(cloned)

        formatted = await super()._format(cleaned_msgs)
        if not self.include_reasoning_content:
            return formatted

        # 在格式化后的 OpenAI 消息序列中定位最后一条真实 user 消息，为其后的 assistant 消息补齐 reasoning_content
        last_openai_user_idx = -1
        for k, item in enumerate(formatted):
            if item.get("role") == "user":
                c_val = item.get("content")
                first_txt = ""
                if isinstance(c_val, list) and c_val and isinstance(c_val[0], dict):
                    first_txt = str(c_val[0].get("text") or "")
                elif isinstance(c_val, str):
                    first_txt = c_val
                if not first_txt.startswith("<system-info>The following are the image contents"):
                    last_openai_user_idx = k

        seq_cursor = 0
        for item in formatted[last_openai_user_idx + 1 :]:
            if item.get("role") != "assistant":
                continue
            t_calls = item.get("tool_calls") or []
            first_tid = str(t_calls[0].get("id") or "") if t_calls and isinstance(t_calls[0], dict) else ""
            if first_tid and first_tid in thinking_by_tool_id:
                r_text = thinking_by_tool_id[first_tid]
            elif seq_cursor < len(assistant_thinking_seq):
                r_text = assistant_thinking_seq[seq_cursor]
            else:
                r_text = ""
            seq_cursor += 1

            item["reasoning_content"] = r_text
            if item.get("content") is None and t_calls:
                item["content"] = ""

        return formatted


def create_formatter_for_model(model_name: str, promote_tool_result_images: bool = False) -> ReasoningAwareOpenAIFormatter:
    """根据目标模型是否为慢思考推理模型，创建自动适配 `reasoning_content` 的格式化器。"""
    return ReasoningAwareOpenAIFormatter(
        include_reasoning_content=is_reasoning_model(model_name),
        promote_tool_result_images=promote_tool_result_images,
    )


def _check_finish_length(chunk_or_resp: Any) -> None:
    """检查响应帧是否因输出长度受限截断，一旦发现立即中断避免半截工具参数执行。"""
    choices = getattr(chunk_or_resp, "choices", None) or []
    if any(getattr(choice, "finish_reason", None) == "length" for choice in choices):
        raise ModelOutputTruncatedError("模型单次输出达到最大 Token 限制被截断，请拆分子任务或分章编写后重试。")


class _LengthCheckedStream:
    """包装 OpenAI 异步流，在 SDK 拼接块之前拦截 finish_reason=length。"""

    def __init__(self, response: Any):
        self._response = response
        self._stream: Any = None

    async def __aenter__(self):
        self._stream = await self._response.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self._response.__aexit__(*args)

    async def __aiter__(self):
        async for item in self._stream:
            raw = item.chunk if getattr(item, "type", None) == "chunk" else item
            _check_finish_length(raw)
            yield item


class GuardedOpenAIChatModel(OpenAIChatModel):
    """扩展 AgentScope OpenAIChatModel，补齐流式与非流式输出截断硬拦截。"""

    async def _parse_openai_stream_response(self, start_datetime, response, structured_model=None):
        async for result in super()._parse_openai_stream_response(
            start_datetime, _LengthCheckedStream(response), structured_model
        ):
            yield result

    def _parse_openai_completion_response(self, start_datetime, response, structured_model=None):
        _check_finish_length(response)
        return super()._parse_openai_completion_response(start_datetime, response, structured_model)


def is_transient_error(error: BaseException) -> bool:
    """判断异常是否属于网络抖动、限流 (429) 或上游临时过载 (5xx)，仅对这类错误自动重试。"""
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status in (408, 409, 425, 429) or 500 <= status < 600
    if isinstance(error, (ConnectionError, TimeoutError, httpx.TransportError, APIConnectionError)):
        return True
    if isinstance(error, APIError):
        code = str(getattr(error, "code", "") or "").lower()
        msg = str(getattr(error, "message", "") or "")
        if "unavailable" in code or "overloaded" in code or re.search(r"temporarily unavailable", msg, re.I):
            return True
    return False


class ResilientChatModel(ChatModelBase):
    """
    为底层对话模型提供最多 3 次指数退避传输重试，并支持在流式接收过程中实时回调增量文本。
    对慢思考模型自动放宽单轮流式等待窗口（360s），确保长篇多章节逐表算账审查不被误判超时。
    """

    def __init__(
        self,
        inner_model: ChatModelBase,
        on_log: Callable[[str, dict[str, Any]], None] | None = None,
        on_text_delta: Callable[[str], None] | None = None,
    ):
        super().__init__(model_name=inner_model.model_name, stream=False)
        self.inner_model = inner_model
        self.on_log = on_log
        self.on_text_delta = on_text_delta
        self._timeout_sec = 360 if is_reasoning_model(inner_model.model_name) else 240

    async def __call__(self, *args, **kwargs):
        for attempt in range(1, 4):
            emitted_len = 0
            try:
                async with asyncio.timeout(self._timeout_sec):
                    resp = await self.inner_model(*args, **kwargs)
                    if inspect.isasyncgen(resp):
                        final_chunk = None
                        try:
                            async for chunk in resp:
                                final_chunk = chunk
                                if self.on_text_delta is not None and attempt == 1:
                                    full_text = "".join(
                                        b.get("text", "")
                                        for b in (getattr(chunk, "content", None) or [])
                                        if isinstance(b, dict) and b.get("type") == "text"
                                    )
                                    if len(full_text) > emitted_len:
                                        self.on_text_delta(full_text[emitted_len:])
                                        emitted_len = len(full_text)
                        finally:
                            await resp.aclose()
                        if final_chunk is None:
                            raise ConnectionError("模型流式连接提前关闭，未返回有效响应")
                        return final_chunk
                    return resp
            except LengthFinishReasonError as exc:
                raise ModelOutputTruncatedError("模型输出达到长度上限被截断") from exc
            except (OSError, httpx.HTTPError, APIError, TimeoutError) as exc:
                if not is_transient_error(exc) or attempt == 3:
                    raise
                delay = min(12.0, float(2 ** (attempt - 1)))
                if self.on_log:
                    self.on_log("model.retry", {"attempt": attempt, "delay_sec": delay, "error": type(exc).__name__})
                await asyncio.sleep(delay)


def create_chat_model(
    api_key: str,
    base_url: str,
    model_name: str,
    max_output_tokens: int | None = None,
    http_client: httpx.AsyncClient | None = None,
    on_log: Callable[[str, dict[str, Any]], None] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> ResilientChatModel:
    """构建带流式推送、长度保护、慢思考超时适配与自动重试能力的标准 AgentScope 模型实例。"""
    gen_kwargs = build_generation_kwargs(model_name, base_url, max_output_tokens)
    req_timeout = 300 if is_reasoning_model(model_name) else 180
    raw_model = GuardedOpenAIChatModel(
        model_name=model_name,
        api_key=api_key,
        stream=True,
        client_kwargs={
            "base_url": base_url,
            "timeout": req_timeout,
            "max_retries": 0,
            **({"http_client": http_client} if http_client is not None else {}),
        },
        generate_kwargs=gen_kwargs,
    )
    return ResilientChatModel(raw_model, on_log=on_log, on_text_delta=on_text_delta)

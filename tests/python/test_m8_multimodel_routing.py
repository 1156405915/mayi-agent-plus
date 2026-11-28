"""M8 多模型分工路由与 `deepseek-reasoner` 慢思考多轮工具调用协议适配单元测试。"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agentscope.message import Msg
from agentscope.model import ChatModelBase, ChatResponse

from runtime.model_factory import (
    DEFAULT_VISION_MODEL,
    ReasoningAwareOpenAIFormatter,
    build_generation_kwargs,
    create_formatter_for_model,
    is_reasoning_model,
    resolve_model_routing,
)
from runtime.tools_subagent import SubAgentPoolTool


class RecordingMockModel(ChatModelBase):
    """记录每次调用收到的格式化 OpenAI messages 队列，支持模拟输出 thinking + tool_use 复合帧。"""

    def __init__(self, model_name: str, turns: list[list[dict[str, Any]]]):
        super().__init__(model_name=model_name, stream=False)
        self._turns = list(turns)
        self.call_history: list[list[dict[str, Any]]] = []

    async def __call__(self, messages, tools=None, **kwargs):
        self.call_history.append(messages)
        if not self._turns:
            return ChatResponse(content=[{"type": "text", "text": f"{self.model_name} 执行完成"}])
        return ChatResponse(content=self._turns.pop(0))


class MultiModelRoutingTests(unittest.TestCase):
    """验证快写模型/慢思考质检模型/`qwen3-vl-plus` 视觉模型路由及 `reasoning_content` 协议回传。"""

    def test_generation_kwargs_and_vision_qwen3_routing_defaults(self) -> None:
        """快写模型应禁用冗余思考链，而 deepseek-reasoner 必须保留思考链并获 32768 输出预算，视觉默认对齐 qwen3-vl-plus。"""
        self.assertEqual(DEFAULT_VISION_MODEL, "qwen3-vl-plus")
        self.assertTrue(is_reasoning_model("deepseek-reasoner"))
        self.assertTrue(is_reasoning_model("deepseek/deepseek-r1"))
        self.assertFalse(is_reasoning_model("deepseek-chat"))
        self.assertFalse(is_reasoning_model("deepseek-flash"))

        fast_kw = build_generation_kwargs("deepseek-flash", "https://api.deepseek.com")
        self.assertEqual(fast_kw["max_tokens"], 32768)
        self.assertEqual(fast_kw.get("extra_body"), {"thinking": {"type": "disabled"}})

        reasoner_kw = build_generation_kwargs("deepseek-reasoner", "https://api.deepseek.com")
        self.assertEqual(reasoner_kw["max_tokens"], 32768)
        self.assertNotIn("extra_body", reasoner_kw)

        routing = resolve_model_routing({"api_key": "sk-test", "model": "deepseek-flash", "reasoning_model": "deepseek-reasoner"})
        self.assertEqual(routing["fast_model"], "deepseek-flash")
        self.assertEqual(routing["reasoning_model"], "deepseek-reasoner")
        self.assertEqual(routing["vision"]["model"], "qwen3-vl-plus")
        self.assertFalse(routing["vision"]["enabled"])

        fallback_routing = resolve_model_routing({"api_key": "sk-test", "model": "deepseek-chat", "vision_api_key": "sk-vl"})
        self.assertEqual(fallback_routing["reasoning_model"], "deepseek-chat")
        self.assertTrue(fallback_routing["vision"]["enabled"])

    def test_reasoning_aware_formatter_preserves_current_turn_reasoning_and_drops_old_turns(self) -> None:
        """验证当前回合 tool_calls 消息严格携带 reasoning_content（缺失兜底补空串），历史已完成用户回合自动剥离旧思考链。"""
        async def _run():
            msgs = [
                Msg("system", "系统提示词", "system"),
                # 第一轮（历史已完成回合）：包含旧 thinking，按 DeepSeek 规范不应在下一轮回传
                Msg("user", "先看目录", "user"),
                Msg(
                    "assistant",
                    [
                        {"type": "thinking", "thinking": "历史旧思考链不应跨回合回传"},
                        {"type": "tool_use", "id": "old_call", "name": "scan_directory", "input": {}},
                    ],
                    "assistant",
                ),
                Msg(
                    "system",
                    [{"type": "tool_result", "id": "old_call", "name": "scan_directory", "output": [{"type": "text", "text": "ok"}]}],
                    "system",
                ),
                Msg("assistant", [{"type": "thinking", "thinking": "旧总结思考"}, {"type": "text", "text": "目录已扫描"}], "assistant"),
                # 第二轮（当前正在执行的多步工具调用回合）：必须原样回传 reasoning_content！
                Msg("user", "开始执行青天严苛质检", "user"),
                Msg(
                    "assistant",
                    [
                        {"type": "thinking", "thinking": "逐表核验第3章水稳基层7d无侧限抗压强度与JGJ/T 46-2024"},
                        {"type": "tool_use", "id": "cur_call_1", "name": "read_lines", "input": {"path": "drafts/03.md"}},
                    ],
                    "assistant",
                ),
                Msg(
                    "system",
                    [{"type": "tool_result", "id": "cur_call_1", "name": "read_lines", "output": [{"type": "text", "text": "3.5MPa"}]}],
                    "system",
                ),
                # 模拟从无 thinking 检查点恢复的半截 tool_use 消息：必须自动补空串 "" 防止 HTTP 400
                Msg(
                    "assistant",
                    [{"type": "tool_use", "id": "cur_call_2", "name": "read_lines", "input": {"path": "drafts/04.md"}}],
                    "assistant",
                ),
                Msg(
                    "system",
                    [{"type": "tool_result", "id": "cur_call_2", "name": "read_lines", "output": [{"type": "text", "text": "240d"}]}],
                    "system",
                ),
            ]

            fmt_reasoner = create_formatter_for_model("deepseek-reasoner")
            formatted = await fmt_reasoner.format(msgs)

            # 1. 原 Msg 内存中的 thinking 块未被破坏
            self.assertEqual(msgs[6].get_content_blocks("thinking")[0]["thinking"], "逐表核验第3章水稳基层7d无侧限抗压强度与JGJ/T 46-2024")

            # 2. 历史旧回合的 assistant 消息不包含 reasoning_content
            old_assistants = [m for m in formatted[:5] if m.get("role") == "assistant"]
            self.assertEqual(len(old_assistants), 2)
            for oa in old_assistants:
                self.assertNotIn("reasoning_content", oa)

            # 3. 当前回合的两条 assistant tool_calls 消息均准确携带 reasoning_content 与空串 content
            cur_assistants = [m for m in formatted[5:] if m.get("role") == "assistant"]
            self.assertEqual(len(cur_assistants), 2)
            self.assertEqual(
                cur_assistants[0]["reasoning_content"],
                "逐表核验第3章水稳基层7d无侧限抗压强度与JGJ/T 46-2024",
            )
            self.assertEqual(cur_assistants[0]["content"], "")
            self.assertEqual(cur_assistants[1]["reasoning_content"], "")

            # 4. 切换给普通快写模型格式化同一份记忆时，干净剥离 thinking 且不注入 reasoning_content
            fmt_fast = ReasoningAwareOpenAIFormatter(include_reasoning_content=False)
            fast_out = await fmt_fast.format(msgs)
            self.assertTrue(all("reasoning_content" not in m for m in fast_out))

        asyncio.run(_run())

    def test_subagent_pool_routes_inspector_to_reasoner_and_author_to_fast_model(self) -> None:
        """验证 SubAgentPoolTool 按角色自动分流：author/researcher 走快写模型，inspector/reviewer 走慢思考模型并回传思考链。"""
        async def _run():
            with tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp) / "ws"
                (ws / "drafts").mkdir(parents=True)

                fast_instances: list[RecordingMockModel] = []
                reasoner_instances: list[RecordingMockModel] = []

                def build_fast():
                    m = RecordingMockModel(
                        "deepseek-flash",
                        [
                            [
                                {
                                    "type": "tool_use",
                                    "id": "w_draft",
                                    "name": "write_workspace_file",
                                    "input": {"path": "drafts/01.md", "content": "# 第1章 概况\n正文内容"},
                                }
                            ],
                            [{"type": "text", "text": "章节撰写完毕"}],
                        ],
                    )
                    fast_instances.append(m)
                    return m

                def build_reasoner():
                    m = RecordingMockModel(
                        "deepseek-reasoner",
                        [
                            [
                                {"type": "thinking", "thinking": "第一步先读取第1章核对清单量与规范号"},
                                {
                                    "type": "tool_use",
                                    "id": "r_insp",
                                    "name": "write_workspace_file",
                                    "input": {"path": "03-qingtian-review.md", "content": "# 质检通过"},
                                },
                            ],
                            [
                                {"type": "thinking", "thinking": "确认落盘成功，汇总五维得分"},
                                {"type": "text", "text": "严苛质检完成"},
                            ],
                        ],
                    )
                    reasoner_instances.append(m)
                    return m

                events: list[dict[str, Any]] = []
                pool = SubAgentPoolTool(
                    workspace_dir=ws,
                    source_dir=ws,
                    model_builder=build_fast,
                    reasoning_model_builder=build_reasoner,
                    on_event=events.append,
                )

                res = await pool.run_subagents([
                    {"id": "t_author", "title": "写第1章", "role": "author", "prompt": "写第1章", "output_file": "drafts/01.md"},
                    {"id": "t_insp", "title": "青天终审", "role": "inspector", "prompt": "严审全稿", "output_file": "03-qingtian-review.md"},
                ])
                self.assertEqual(res["succeeded"], 2)
                by_id = {r["id"]: r for r in res["results"]}
                self.assertEqual(by_id["t_author"]["model"], "deepseek-flash")
                self.assertEqual(by_id["t_insp"]["model"], "deepseek-reasoner")

                # 验证 inspector 第 2 步请求模型时，上一轮 assistant 的 tool_calls 消息中确实原样携带了 reasoning_content！
                self.assertEqual(len(reasoner_instances), 1)
                second_req_msgs = reasoner_instances[0].call_history[1]
                assistant_tool_msgs = [m for m in second_req_msgs if m.get("role") == "assistant" and m.get("tool_calls")]
                self.assertEqual(len(assistant_tool_msgs), 1)
                self.assertEqual(assistant_tool_msgs[0].get("reasoning_content"), "第一步先读取第1章核对清单量与规范号")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()

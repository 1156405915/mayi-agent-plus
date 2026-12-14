"""M13 阶段一回归测试：切换只读资料目录时保留历史检查点记忆与已加载技能，并注入显式目录切换系统事件。"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agentscope.memory import InMemoryMemory
from agentscope.message import Msg
from agentscope.model import ChatModelBase, ChatResponse

from runtime.orchestrator import run_orchestrator_turn
from runtime.session_state import SessionStateManager


class _RecordingModel(ChatModelBase):
    """记录每次收到的消息批次并直接文本作答的离线替身模型。"""

    def __init__(self) -> None:
        super().__init__(model_name="m13-mock", stream=False)
        self.batches: list[Any] = []

    async def __call__(self, messages, tools=None, **kwargs):
        self.batches.append(messages)
        return ChatResponse(content=[{"type": "text", "text": "已知悉资料目录切换。"}])


class SourceSwitchContinuityTests(unittest.TestCase):
    """验证阶段一修复的“切换资料目录即清空全部记忆”的主从记忆分裂问题。"""

    def test_checkpoint_survives_source_dir_switch_with_notice(self) -> None:
        """切换 sourceDir 后：检查点仍被加载、技能规程仍被注入、且模型收到目录切换系统事件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            old_src = root / "old_src"
            new_src = root / "new_src"
            for d in (ws, old_src, new_src):
                d.mkdir()

            state_mgr = SessionStateManager(ws)

            async def _prepare() -> None:
                mem = InMemoryMemory()
                await mem.add(Msg("user", "请记住暗号：青天九九", "user"))
                await mem.add(Msg("assistant", "已记住暗号。", "assistant"))
                state_mgr.save(str(old_src.resolve()), mem, ["document-authoring"], [])

            asyncio.run(_prepare())

            # 管理器层面：不再返回 None，而是携带切换来源标记
            loaded = state_mgr.load(str(new_src.resolve()))
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["source_changed_from"], str(old_src.resolve()))
            same = state_mgr.load(str(old_src.resolve()))
            self.assertIsNone(same["source_changed_from"])

            model = _RecordingModel()
            events: list[dict[str, Any]] = []
            res = asyncio.run(
                run_orchestrator_turn(
                    request={"workspace": str(ws), "source_directory": str(new_src), "prompt": "继续"},
                    project_root=PROJECT_ROOT,
                    emit=events.append,
                    wait_gate_response=lambda _gid: {"approved": True},
                    auto_approve=True,
                    model_override=model,
                )
            )
            self.assertEqual(res["status"], "completed")
            sent = json.dumps(model.batches[0], ensure_ascii=False, default=str)
            self.assertIn("青天九九", sent, "切换目录后历史记忆不应丢失")
            self.assertIn("已激活技能规程：`document-authoring`", sent, "已加载技能不应丢失")
            self.assertIn("只读参考资料目录已由", sent, "应注入目录切换系统事件")
            self.assertTrue(
                any(e.get("event") == "state.source_directory_switched" for e in events if e.get("type") == "log")
            )

            # 本轮结束后检查点已绑定新目录，下一轮不应重复注入切换事件
            again = state_mgr.load(str(new_src.resolve()))
            self.assertIsNone(again["source_changed_from"])


if __name__ == "__main__":
    unittest.main()

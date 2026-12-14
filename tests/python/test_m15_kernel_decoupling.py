"""M15 回归测试：验证 `runtime/` 通用薄内核零行业词硬编码解耦与 `skill_profile.json` 按需动态挂载机制。"""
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

from agentscope.model import ChatModelBase, ChatResponse

from runtime.skill_loader import SkillRegistry
from runtime.tools_fs import WorkspaceFS
from runtime.tools_subagent import SubAgentPoolTool


class _PromptCaptureModel(ChatModelBase):
    """捕获子代理调用时传入的完整系统提示词与消息列表。"""

    def __init__(self, name: str = "capture-mock") -> None:
        super().__init__(model_name=name, stream=False)
        self.captured_messages: list[list[dict[str, Any]]] = []

    async def __call__(self, messages, tools=None, **kwargs):
        self.captured_messages.append(messages)
        return ChatResponse(content=[{"type": "text", "text": "子任务执行完毕。"}])


class KernelDomainDecouplingTests(unittest.TestCase):
    """确保 `runtime/` 源码 100% 领域无关，而激活 `document-authoring` 后完整获得青天招投标领域规程。"""

    def test_runtime_source_contains_zero_hardcoded_bidding_or_construction_terms(self) -> None:
        """静态架构边界守卫：`runtime/*.py` 内严禁再出现建筑施工或招投标评标专属术语硬编码。"""
        forbidden_terms = (
            "施工蓝图",
            "招标文件",
            "评标",
            "青天",
            "暗标",
            "JGJ 46",
            "JGJ/T 46",
            "GB 55",
            "qingtian",
            "评定分离",
            "横断面",
        )
        runtime_dir = PROJECT_ROOT / "runtime"
        violations: list[str] = []
        for py_file in sorted(runtime_dir.glob("*.py")):
            content = py_file.read_text(encoding="utf-8")
            for term in forbidden_terms:
                if term in content:
                    violations.append(f"{py_file.name} 残留领域耦合词: `{term}`")
        self.assertEqual(violations, [], f"通用薄内核出现行业词汇回潮: {violations}")

    def test_dynamic_skill_profile_injection_only_when_skill_activated(self) -> None:
        """未激活技能时子代理使用纯净通用提示词；激活 `document-authoring` 后自动获得建筑强条与青天雷达快照。"""
        registry = SkillRegistry(PROJECT_ROOT / "skills")
        protected = registry.all_protected_workspace_paths()
        self.assertIn(".workspace/qingtian_certificate.json", protected)

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / ".workspace").mkdir(parents=True)
            (ws / ".workspace" / "qingtian_radar.json").write_text(
                json.dumps({"radar_score": 96.5, "marker": "QINGTIAN_RADAR_SNAPSHOT_HIT"}),
                encoding="utf-8",
            )

            # 1. WorkspaceFS 物理拦截对技能受保护准入证文件的手工写入
            fs = WorkspaceFS(ws, ws, protected_paths=protected)
            with self.assertRaises(PermissionError):
                fs.write_workspace_file(".workspace/qingtian_certificate.json", "{}")

            # 2. 未激活任何行业技能（模拟通用调研/软件可研场景）：提示词不含建筑规范且不注入青天雷达
            active_skills: list[str] = []
            generic_model = _PromptCaptureModel("generic-fast")
            pool = SubAgentPoolTool(
                workspace_dir=ws,
                source_dir=ws,
                model_builder=lambda: generic_model,
                reasoning_model_builder=lambda: generic_model,
                skill_profile_resolver=lambda: registry.resolve_active_profile(active_skills),
                protected_paths=protected,
            )

            asyncio.run(
                pool.run_subagents([
                    {"id": "g1", "title": "通用审查", "role": "inspector", "prompt": "检查报告逻辑"},
                ])
            )
            generic_sys = json.dumps(generic_model.captured_messages[0][0], ensure_ascii=False)
            self.assertNotIn("评定分离", generic_sys)
            self.assertNotIn("JGJ/T 46-2024", generic_sys)
            self.assertNotIn("QINGTIAN_RADAR_SNAPSHOT_HIT", generic_sys)

            # 3. 激活 `document-authoring` 技能后：自动挂载青天首席评标质检官规程、建筑规范红线及雷达快照
            active_skills.append("document-authoring")
            bidding_model = _PromptCaptureModel("bidding-model")
            pool_bidding = SubAgentPoolTool(
                workspace_dir=ws,
                source_dir=ws,
                model_builder=lambda: bidding_model,
                reasoning_model_builder=lambda: bidding_model,
                skill_profile_resolver=lambda: registry.resolve_active_profile(active_skills),
                protected_paths=protected,
            )
            asyncio.run(
                pool_bidding.run_subagents([
                    {"id": "b_auth", "title": "写道路章", "role": "author", "prompt": "撰写道路工程"},
                    {"id": "b_insp", "title": "青天终审", "role": "inspector", "prompt": "执行五维终审"},
                ])
            )
            joined_prompts = json.dumps(bidding_model.captured_messages, ensure_ascii=False)
            self.assertIn("JGJ/T 46-2024", joined_prompts)
            self.assertIn("评定分离", joined_prompts)
            self.assertIn("QINGTIAN_RADAR_SNAPSHOT_HIT", joined_prompts)


if __name__ == "__main__":
    unittest.main()

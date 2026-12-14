"""M12 回归单元测试：进程树整棵强杀防孤儿泄漏、正式交付物无锁隔离副本测页与异步非阻塞门禁。"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from docx import Document

from packages.doc_engine.docx_auditor import measure_real_page_count
from runtime.tools_exec import PythonExecTool
from runtime.tools_human import HumanInteractionTool


def _pid_exists(pid: int) -> bool:
    """跨平台探测指定 PID 的进程是否仍然存活。"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in (res.stdout or "")
    try:
        import os

        os.kill(pid, 0)
        return True
    except OSError:
        return False


class TestProcessLifecycleAndLockFreeProbe(unittest.TestCase):
    """验证缺陷二修复：无锁隔离副本测页、超时整棵进程树强杀以及异步门禁不冻结事件循环。"""

    def test_measure_real_page_count_uses_isolated_temp_probe_without_locking_deliverable(self) -> None:
        """
        验证 `measure_real_page_count` 先将 `.docx` 拷入隔离临时目录测页：
        1. 传给排版引擎子进程的路径必须是 `mayi_page_probe_*` 临时副本而非 `deliverables/` 原文件；
        2. 测页全过程及结束后，正式交付目录零残留文件且正式 `.docx` 可随时覆盖写入；
        3. 测页结束后隔离临时目录自动清理回收。
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            deliverables_dir = tmp_path / "deliverables"
            deliverables_dir.mkdir(parents=True, exist_ok=True)
            formal_docx = deliverables_dir / "正式施组交付物.docx"

            doc = Document()
            doc.add_heading("第1章 工程概况", level=1)
            doc.add_paragraph("测试隔离副本测页防文件锁死机制。")
            doc.save(str(formal_docx))

            captured_cmds: list[list[str]] = []
            observed_probe_dirs: list[Path] = []
            tc = self

            class _FakePopen:
                """模拟 Word COM 测页子进程，校验其打开的文件路径并模拟返回 18 页。"""

                def __init__(self, cmd: list[str], **kwargs: Any) -> None:
                    self.pid = 999991
                    captured_cmds.append(list(cmd))
                    joined = " ".join(cmd)
                    tc.assertNotIn(str(formal_docx), joined)
                    tc.assertIn("mayi_page_probe_", joined)
                    for part in cmd:
                        if "measure_probe.docx" in part:
                            idx = part.find("measure_probe.docx")
                            prefix = part[:idx].split("'")[-1]
                            probe_p = Path(prefix)
                            if probe_p.exists():
                                observed_probe_dirs.append(probe_p)

                def communicate(self, timeout: int | None = None) -> tuple[str, str]:
                    # 在测页执行期间，正式交付文件依然可以被自由写入，证明零文件句柄锁占用
                    with formal_docx.open("ab") as fh:
                        fh.write(b"")
                    return ("PAGES=18\n", "")

                def poll(self) -> int:
                    return 0

            with patch("packages.doc_engine.docx_auditor.subprocess.Popen", side_effect=_FakePopen):
                res = measure_real_page_count(formal_docx, timeout_sec=10)

            self.assertEqual(res["pages"], 18)
            self.assertTrue(captured_cmds, "应调用子进程执行排版测页")
            self.assertEqual(list(deliverables_dir.iterdir()), [formal_docx], "正式交付目录不得残留任何临时或锁文件")
            for p_dir in observed_probe_dirs:
                self.assertFalse(p_dir.exists(), f"测页完成后应自动清理临时探测目录: {p_dir}")

    def test_run_python_timeout_kills_grandchild_process_tree_without_pipe_hang(self) -> None:
        """
        验证 `PythonExecTool.run_python` 在脚本超时且派生了继承 stdout/stderr 管道的孙子进程时：
        1. 不会在 `communicate()` 上无限挂起，必须在超时上限附近迅速抛出 `TimeoutError`；
        2. 派生的孙子进程被整树强杀回收，不留后台孤儿进程。
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws_dir = tmp_path / "ws"
            src_dir = tmp_path / "src"
            skills_dir = tmp_path / "skills"
            ws_dir.mkdir()
            src_dir.mkdir()
            skills_dir.mkdir()

            pid_file = ws_dir / "grandchild.pid"
            code = f"""
import subprocess, sys, time
from pathlib import Path
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path({str(pid_file)!r}).write_text(str(grandchild.pid), encoding="utf-8")
sys.stdout.flush()
time.sleep(60)
"""
            tool = PythonExecTool(
                project_root=Path(__file__).resolve().parents[2],
                workspace_dir=ws_dir,
                source_dir=src_dir,
                skills_root=skills_dir,
            )

            t0 = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, "整树强制回收"):
                tool.run_python(code=code, timeout_sec=5)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 12.0, f"超时回收耗时异常 ({elapsed:.1f}s)，疑似孙子进程管道阻塞")
            self.assertTrue(pid_file.is_file(), "测试脚本应已记录孙子进程 PID")
            grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.3)
            self.assertFalse(
                _pid_exists(grandchild_pid),
                f"孙子进程 PID={grandchild_pid} 未被整树强杀，发生孤儿进程泄漏！",
            )

    def test_async_ask_user_gate_does_not_freeze_event_loop_and_detects_edits(self) -> None:
        """
        验证异步版 `HumanInteractionTool.ask_user_gate`：
        1. 在等待阻塞式 `wait_gate_response` 期间将 I/O 卸载至后台线程，不冻结主 `asyncio` 事件循环上的并发心跳协程；
        2. 准确识别门禁挂起期间用户在右栏编辑器手工修改保存的 `review_files`。
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plan_path = tmp_path / "02-plan.md"
            plan_path.write_text("# 初始大纲\n- 第一章", encoding="utf-8")
            emitted: list[dict[str, Any]] = []
            heartbeat_ticks = 0

            def blocking_wait_gate(gate_id: str) -> dict[str, Any]:
                """模拟宿主等待用户思考 0.25s 期间顺手改了右栏大纲并点击确认放行。"""
                self.assertTrue(bool(gate_id))
                time.sleep(0.25)
                plan_path.write_text("# 用户微调后大纲\n- 第一章\n- 第二章 重难点专篇", encoding="utf-8")
                return {"approved": True, "feedback": "已补充第二章，请继续"}

            async def _runner() -> dict[str, Any]:
                nonlocal heartbeat_ticks
                tool = HumanInteractionTool(
                    workspace_dir=tmp_path,
                    emit_event=emitted.append,
                    wait_gate_response=blocking_wait_gate,
                    auto_approve=False,
                )

                async def _background_ticker() -> None:
                    nonlocal heartbeat_ticks
                    for _ in range(4):
                        await asyncio.sleep(0.04)
                        heartbeat_ticks += 1

                ticker_task = asyncio.create_task(_background_ticker())
                result = await tool.ask_user_gate(
                    title="确认大纲规划",
                    summary="请审阅大纲规划",
                    review_files=["02-plan.md"],
                )
                await ticker_task
                return result

            gate_res = asyncio.run(_runner())
            self.assertEqual(heartbeat_ticks, 4, "门禁等待期间主 asyncio 事件循环不应被同步阻塞冻结")
            self.assertTrue(emitted and emitted[0]["type"] == "gate")
            self.assertTrue(gate_res["approved"])
            self.assertEqual(gate_res["modified_files"], ["02-plan.md"])


if __name__ == "__main__":
    unittest.main()

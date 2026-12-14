"""M13 阶段二回归测试：常驻守护内核多会话多路复用、门禁 Future 唤醒、定向软取消、LRU 淘汰与真实进程握手。"""
from __future__ import annotations

import asyncio
import functools
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agentscope.model import ChatModelBase, ChatResponse

from runtime.daemon import FrameWriter, RuntimeDaemon
from runtime.orchestrator import run_orchestrator_turn


def _pid_alive(pid: int) -> bool:
    """跨平台判断进程是否存活。"""
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False)
        return str(pid) in (out.stdout or "")
    import os

    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


async def _wait_for(frames: list[dict[str, Any]], pred, timeout: float = 8.0) -> dict[str, Any]:
    """轮询等待满足条件的帧出现，超时则抛出断言错误。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for f in frames:
            if pred(f):
                return f
        await asyncio.sleep(0.02)
    raise AssertionError(f"等待帧超时，已收到: {[f.get('op') for f in frames]}")


class _GateCallingModel(ChatModelBase):
    """第一次调用触发 ask_user_gate 工具，第二次直接文本收尾的离线替身模型。"""

    def __init__(self) -> None:
        super().__init__(model_name="daemon-mock", stream=False)
        self.calls = 0

    async def __call__(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return ChatResponse(content=[{
                "type": "tool_use",
                "id": "gate_call_1",
                "name": "ask_user_gate",
                "input": {"title": "确认规划", "summary": "请确认", "review_files": []},
            }])
        return ChatResponse(content=[{"type": "text", "text": "门禁已放行，任务完成。"}])


class DaemonMultiplexingTests(unittest.TestCase):
    """验证阶段二常驻守护内核的核心并发与隔离语义。"""

    def test_two_sessions_interleave_and_gate_future_wakeup(self) -> None:
        """会话 A 挂起在门禁期间，会话 B 可独立完成；gate.respond 精准唤醒 A 并透传决策。"""
        frames: list[dict[str, Any]] = []

        async def fake_runner(request, project_root, emit, wait_gate_response, **kw):
            assert "http_client" in kw and "process_registry" in kw
            emit({"type": "delta", "text": f"hello-{request['prompt']}"})
            if request["prompt"] == "A":
                resp = await wait_gate_response("g1")
                emit({"type": "delta", "text": f"gate:{resp['approved']}:{resp['feedback']}"})
            return {"status": "completed"}

        async def _run() -> None:
            daemon = RuntimeDaemon(PROJECT_ROOT, FrameWriter(sink=frames.append), turn_runner=fake_runner)
            await daemon.handle_frame({"op": "turn.start", "sessionId": "A", "turnId": "tA", "prompt": "A"})
            await daemon.handle_frame({"op": "turn.start", "sessionId": "B", "turnId": "tB", "prompt": "B"})
            await _wait_for(frames, lambda f: f.get("op") == "turn.completed" and f.get("sessionId") == "B")
            self.assertTrue(daemon.actors["A"].busy, "A 应仍挂起在门禁上")

            # 同一会话重复发起应被拒绝
            await daemon.handle_frame({"op": "turn.start", "sessionId": "A", "turnId": "tA2", "prompt": "A"})
            busy = await _wait_for(frames, lambda f: f.get("op") == "turn.failed" and f.get("turnId") == "tA2")
            self.assertEqual(busy["errorType"], "SessionBusy")

            await daemon.handle_frame({"op": "gate.respond", "sessionId": "A", "gateId": "g1", "approved": True, "feedback": "OK"})
            done_a = await _wait_for(frames, lambda f: f.get("op") == "turn.completed" and f.get("sessionId") == "A")
            self.assertEqual(done_a["status"], "ok")
            a_texts = [f["event"]["text"] for f in frames if f.get("op") == "turn.event" and f["sessionId"] == "A"]
            self.assertEqual(a_texts, ["hello-A", "gate:True:OK"])
            b_texts = [f["event"]["text"] for f in frames if f.get("op") == "turn.event" and f["sessionId"] == "B"]
            self.assertEqual(b_texts, ["hello-B"], "会话事件不得串台")
            await daemon.shutdown()

        asyncio.run(_run())

    def test_cancel_kills_session_subprocess_without_affecting_others(self) -> None:
        """取消会话 C 时整树强杀其登记子进程并回写 cancelled 终态，同时并行的会话 D 照常完成。"""
        frames: list[dict[str, Any]] = []
        spawned: list[subprocess.Popen[Any]] = []

        async def fake_runner(request, project_root, emit, wait_gate_response, process_registry, **kw):
            if request["prompt"] == "C":
                proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                spawned.append(proc)
                process_registry.add(proc)
                await asyncio.sleep(60)
            else:
                await asyncio.sleep(0.3)
                emit({"type": "delta", "text": "D-done"})
            return {"status": "completed"}

        async def _run() -> None:
            daemon = RuntimeDaemon(PROJECT_ROOT, FrameWriter(sink=frames.append), turn_runner=fake_runner)
            await daemon.handle_frame({"op": "turn.start", "sessionId": "C", "turnId": "tC", "prompt": "C"})
            await daemon.handle_frame({"op": "turn.start", "sessionId": "D", "turnId": "tD", "prompt": "D"})
            await asyncio.sleep(0.15)
            t0 = time.monotonic()
            await daemon.handle_frame({"op": "turn.cancel", "sessionId": "C"})
            cancelled = await _wait_for(frames, lambda f: f.get("op") == "turn.completed" and f.get("sessionId") == "C")
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertLess(time.monotonic() - t0, 8.0)
            done_d = await _wait_for(frames, lambda f: f.get("op") == "turn.completed" and f.get("sessionId") == "D")
            self.assertEqual(done_d["status"], "ok")
            await daemon.shutdown()

        asyncio.run(_run())
        self.assertTrue(spawned)
        time.sleep(0.3)
        self.assertFalse(_pid_alive(spawned[0].pid), "被取消会话的子进程必须被整树回收")

    def test_real_orchestrator_gate_roundtrip_through_daemon(self) -> None:
        """真实编排器经守护内核运行：ask_user_gate 走协程 Future 挂起，收到 gate.respond 后继续并完成。"""
        frames: list[dict[str, Any]] = []
        model = _GateCallingModel()
        runner = functools.partial(run_orchestrator_turn, model_override=model)

        async def _run(ws: Path) -> None:
            daemon = RuntimeDaemon(PROJECT_ROOT, FrameWriter(sink=frames.append), turn_runner=runner)
            await daemon.handle_frame({
                "op": "turn.start",
                "sessionId": "S",
                "turnId": "t1",
                "workspace": str(ws),
                "sourceDirectory": str(ws),
                "prompt": "开始",
                "config": {"api_key": "", "auto_approve_gates": False},
            })
            gate = await _wait_for(
                frames,
                lambda f: f.get("op") == "turn.event" and f["event"].get("type") == "gate",
                timeout=20,
            )
            gate_id = gate["event"]["id"]
            await daemon.handle_frame({"op": "gate.respond", "sessionId": "S", "gateId": gate_id, "approved": True})
            done = await _wait_for(frames, lambda f: f.get("op") in ("turn.completed", "turn.failed"), timeout=20)
            self.assertEqual(done.get("op"), "turn.completed", done)
            self.assertEqual(done["resultStatus"], "completed")
            await daemon.shutdown()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(_run(Path(tmp)))
            self.assertTrue((Path(tmp) / ".workspace" / ".state" / "checkpoint.json").is_file())

    def test_janitor_evicts_idle_and_overflow_sessions(self) -> None:
        """空闲超时与超出缓存上限的会话 Actor 被淘汰，运行中的会话绝不淘汰。"""
        async def _run() -> None:
            daemon = RuntimeDaemon(
                PROJECT_ROOT, FrameWriter(sink=lambda f: None), idle_evict_sec=100, max_cached_sessions=2,
                ocr_idle_release_sec=1e9,
            )
            now = time.monotonic()
            for i in range(4):
                daemon._actor(f"s{i}").last_active = now - (10 * (4 - i))
            daemon.actors["s0"].last_active = now - 500  # 超时
            res = daemon.janitor_tick(now)
            self.assertEqual(res["evicted"], 2)
            self.assertEqual(sorted(daemon.actors), ["s2", "s3"])

        asyncio.run(_run())

    def test_real_daemon_process_handshake_ping_and_shutdown(self) -> None:
        """真实拉起 `runtime/main.py --daemon`：ready 握手 → ping/pong → 无 Key 轮次友好失败 → 优雅停机退出。"""
        proc = subprocess.Popen(
            [sys.executable, str(PROJECT_ROOT / "runtime" / "main.py"), "--daemon"],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        try:
            def send(frame: dict[str, Any]) -> None:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            def read_until(op: str) -> dict[str, Any]:
                assert proc.stdout is not None
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        raise AssertionError(f"守护进程提前退出，未收到 {op}")
                    frame = json.loads(line)
                    if frame.get("op") == op:
                        return frame

            ready = read_until("daemon.ready")
            self.assertEqual(ready["protocolVersion"], 2)
            send({"op": "daemon.ping", "reqId": "hb1"})
            pong = read_until("daemon.pong")
            self.assertEqual(pong["reqId"], "hb1")

            with tempfile.TemporaryDirectory() as tmp:
                send({
                    "op": "turn.start", "sessionId": "x", "turnId": "t1",
                    "workspace": tmp, "sourceDirectory": tmp, "prompt": "hi", "config": {"api_key": ""},
                })
                failed = read_until("turn.failed")
                self.assertIn("API Key", failed["message"])

                # 守护进程在失败轮次后仍然存活可继续服务
                send({"op": "daemon.ping", "reqId": "hb2"})
                self.assertEqual(read_until("daemon.pong")["reqId"], "hb2")

            send({"op": "daemon.shutdown", "reqId": "bye"})
            read_until("daemon.bye")
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=15), 0)
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()

"""
常驻 Python 守护内核（阶段二）：单进程 + 多会话 NDJSON-RPC 多路复用。

与 `runtime/main.py --ipc`（一轮一进程）并存：
- 守护进程启动时一次性预热 AgentScope / 文档引擎等重型模块，之后每轮对话零冷启动；
- 每个 `sessionId` 对应一个轻量 `SessionActor`，持有当前推理协程、门禁 Future 与活动子进程登记表；
- 推理上下文的唯一权威源仍是磁盘 `.workspace/.state/checkpoint.json`，每轮按需毫秒级加载，
  因此会话 Actor 可随时被 LRU 淘汰而不丢任何记忆；
- `turn.cancel` 只取消目标会话的协程并整树强杀其名下子脚本，不影响其他会话与守护进程本身；
- 宿主（Electron）异常退出导致 stdin EOF 时，守护进程自动清理并退出，绝不残留孤儿进程。
"""
from __future__ import annotations

import asyncio
import ctypes
import gc
import json
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, IO

PROTOCOL_VERSION = 2

TurnRunner = Callable[..., Awaitable[dict[str, Any]]]


class FrameWriter:
    """线程安全的 NDJSON 帧写出器：工具在工作线程中触发的事件与事件循环内的事件不会交错写坏同一行。"""

    def __init__(self, stream: IO[str] | None = None, sink: Callable[[dict[str, Any]], None] | None = None):
        self._stream = stream
        self._sink = sink
        self._lock = threading.Lock()

    def write(self, frame: dict[str, Any]) -> None:
        """序列化并原子写出一帧；测试场景可通过 `sink` 直接收集帧对象。"""
        if self._sink is not None:
            with self._lock:
                self._sink(frame)
            return
        if self._stream is None:
            return
        line = json.dumps(frame, ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self._stream.write(line)
                self._stream.flush()
            except (OSError, ValueError):
                # 宿主管道已关闭时静默丢弃，随后 stdin EOF 会驱动守护进程退出
                pass


@dataclass
class SessionActor:
    """单个工作台会话在守护进程内的运行态：当前轮次协程、待决门禁与活动子进程登记表。"""

    session_id: str
    current_turn_id: str | None = None
    task: asyncio.Task[None] | None = None
    pending_gates: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    processes: set[Any] = field(default_factory=set)
    last_active: float = field(default_factory=time.monotonic)

    @property
    def busy(self) -> bool:
        """当前是否有尚未结束的推理轮次。"""
        return self.task is not None and not self.task.done()


def _current_rss_mb() -> float | None:
    """读取守护进程当前常驻内存（MB），供宿主做内存水位监控；获取失败返回 None。"""
    try:
        import psutil  # type: ignore

        return round(psutil.Process().memory_info().rss / 1024 / 1024, 1)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            # 显式声明 64 位 HANDLE 与指针参数类型，防止默认 32 位 c_int 截断伪句柄 (-1) 导致读取失败。
            get_cur = ctypes.windll.kernel32.GetCurrentProcess
            get_cur.restype = wintypes.HANDLE
            get_mem = getattr(ctypes.windll.kernel32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
            get_mem.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
            get_mem.restype = wintypes.BOOL

            counters = _PMC()
            counters.cb = ctypes.sizeof(_PMC)
            if get_mem(get_cur(), ctypes.byref(counters), counters.cb):
                return round(counters.WorkingSetSize / 1024 / 1024, 1)
        except Exception:
            return None
        return None
    try:
        import resource

        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    except Exception:
        return None


class RuntimeDaemon:
    """全局常驻守护内核：解析宿主控制帧并把每个会话的推理轮次调度为独立的 asyncio 任务。"""

    def __init__(
        self,
        project_root: Path,
        writer: FrameWriter,
        turn_runner: TurnRunner | None = None,
        idle_evict_sec: float = 1800.0,
        max_cached_sessions: int = 8,
        ocr_idle_release_sec: float = 600.0,
    ):
        self.project_root = project_root
        self.writer = writer
        self._turn_runner = turn_runner
        self.idle_evict_sec = idle_evict_sec
        self.max_cached_sessions = max_cached_sessions
        self.ocr_idle_release_sec = ocr_idle_release_sec
        self.actors: dict[str, SessionActor] = {}
        self._http_client: Any = None
        self._shutdown = asyncio.Event()
        self._last_turn_activity = time.monotonic()

    # ------------------------------------------------------------------ 资源

    def _runner(self) -> TurnRunner:
        """延迟解析真实的单轮编排函数，便于单测注入替身执行器。"""
        if self._turn_runner is None:
            from runtime.orchestrator import run_orchestrator_turn

            self._turn_runner = run_orchestrator_turn
        return self._turn_runner

    def _shared_http_client(self) -> Any:
        """懒创建全局共享的 httpx 连接池，所有会话、所有模型复用 TLS 长连接。"""
        if self._http_client is None:
            import httpx

            self._http_client = httpx.AsyncClient(
                follow_redirects=True,
                limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=60),
            )
        return self._http_client

    def _actor(self, session_id: str) -> SessionActor:
        """获取或创建会话 Actor，并刷新其活跃时间戳。"""
        actor = self.actors.get(session_id)
        if actor is None:
            actor = SessionActor(session_id=session_id)
            self.actors[session_id] = actor
        actor.last_active = time.monotonic()
        return actor

    # ------------------------------------------------------------------ 帧调度

    async def handle_frame(self, frame: dict[str, Any]) -> None:
        """按 `op` 字段分派宿主控制帧；未知指令回写 error 帧而非抛异常，保证守护循环永不中断。"""
        op = str(frame.get("op") or "")
        try:
            if op == "turn.start":
                self._start_turn(frame)
            elif op == "gate.respond":
                self._respond_gate(frame)
            elif op == "turn.cancel":
                await self._cancel_session(str(frame.get("sessionId") or ""))
            elif op == "session.evict":
                sid = str(frame.get("sessionId") or "")
                await self._cancel_session(sid)
                self.actors.pop(sid, None)
            elif op == "daemon.ping":
                self.writer.write({
                    "op": "daemon.pong",
                    "reqId": frame.get("reqId"),
                    "activeTurns": sum(1 for a in self.actors.values() if a.busy),
                    "cachedSessions": len(self.actors),
                    "rssMb": _current_rss_mb(),
                })
            elif op == "daemon.shutdown":
                await self.shutdown()
                self.writer.write({"op": "daemon.bye", "reqId": frame.get("reqId")})
            else:
                self.writer.write({"op": "daemon.error", "message": f"未知指令: {op}"})
        except Exception as exc:  # 防御性兜底：单帧处理异常不得拖垮整个守护进程
            self.writer.write({"op": "daemon.error", "message": f"{type(exc).__name__}: {exc}", "reqOp": op})

    def _start_turn(self, frame: dict[str, Any]) -> None:
        """为目标会话启动一轮推理；同一会话串行，不同会话完全并行。"""
        session_id = str(frame.get("sessionId") or "")
        turn_id = str(frame.get("turnId") or "")
        actor = self._actor(session_id)
        if actor.busy:
            self.writer.write({
                "op": "turn.failed",
                "sessionId": session_id,
                "turnId": turn_id,
                "errorType": "SessionBusy",
                "message": "当前会话已有正在执行的任务，请先等待完成或点击停止",
            })
            return
        actor.current_turn_id = turn_id
        self._last_turn_activity = time.monotonic()
        actor.task = asyncio.create_task(self._run_turn(actor, frame), name=f"turn:{session_id}:{turn_id}")

    async def _run_turn(self, actor: SessionActor, frame: dict[str, Any]) -> None:
        """执行单轮推理并把内部事件包装为 `turn.event`，最终必定回写 completed/failed 终态帧。"""
        session_id = actor.session_id
        turn_id = str(frame.get("turnId") or "")
        loop = asyncio.get_running_loop()

        def emit(evt: dict[str, Any]) -> None:
            self.writer.write({"op": "turn.event", "sessionId": session_id, "turnId": turn_id, "event": evt})

        async def wait_gate(gate_id: str) -> dict[str, Any]:
            """门禁挂起改为纯协程 Future 等待：零阻塞线程，收到 gate.respond 帧即刻唤醒。"""
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            actor.pending_gates[gate_id] = fut
            try:
                return await fut
            finally:
                actor.pending_gates.pop(gate_id, None)

        request = {
            "workspace": frame.get("workspace"),
            "source_directory": frame.get("sourceDirectory"),
            "prompt": frame.get("prompt") or "",
            "history": frame.get("history") or [],
            "config": frame.get("config") or {},
        }
        try:
            result = await self._runner()(
                request=request,
                project_root=self.project_root,
                emit=emit,
                wait_gate_response=wait_gate,
                auto_approve=False,
                http_client=self._shared_http_client(),
                process_registry=actor.processes,
            )
            self.writer.write({
                "op": "turn.completed",
                "sessionId": session_id,
                "turnId": turn_id,
                "status": "ok",
                "resultStatus": (result or {}).get("status"),
            })
        except asyncio.CancelledError:
            # 软取消：编排器 finally 已原子保存检查点，下一轮会自动补齐悬空工具回执
            self.writer.write({"op": "turn.completed", "sessionId": session_id, "turnId": turn_id, "status": "cancelled"})
        except Exception as exc:
            self.writer.write({
                "op": "turn.failed",
                "sessionId": session_id,
                "turnId": turn_id,
                "errorType": type(exc).__name__,
                "message": str(exc),
            })
        finally:
            actor.current_turn_id = None
            actor.last_active = time.monotonic()
            self._last_turn_activity = time.monotonic()

    def _respond_gate(self, frame: dict[str, Any]) -> None:
        """把宿主转发的门禁决策投递给对应会话挂起的 Future。"""
        actor = self.actors.get(str(frame.get("sessionId") or ""))
        gate_id = str(frame.get("gateId") or "")
        fut = actor.pending_gates.get(gate_id) if actor else None
        if fut is None or fut.done():
            self.writer.write({
                "op": "daemon.error",
                "message": f"门禁 {gate_id} 已失效或对应任务已结束",
                "sessionId": frame.get("sessionId"),
            })
            return
        fut.set_result({
            "type": "gate_response",
            "id": gate_id,
            "approved": bool(frame.get("approved", True)),
            "feedback": str(frame.get("feedback") or ""),
        })

    async def _cancel_session(self, session_id: str, wait_timeout: float = 5.0) -> None:
        """定向软中断：先整树强杀该会话名下子进程，再取消其推理协程并等待终态帧写出。"""
        from runtime.tools_exec import terminate_process_tree

        actor = self.actors.get(session_id)
        if actor is None:
            return
        for proc in list(actor.processes):
            # taskkill 为短时阻塞调用，卸载到线程避免卡住其他会话的流式输出
            await asyncio.to_thread(terminate_process_tree, proc)
        for fut in list(actor.pending_gates.values()):
            if not fut.done():
                fut.cancel()
        task = actor.task
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=wait_timeout)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

    # ------------------------------------------------------------------ 维护

    def janitor_tick(self, now: float | None = None) -> dict[str, int]:
        """
        单次巡检：
        1. 淘汰空闲超时或超出缓存上限的会话 Actor（记忆在磁盘检查点中，淘汰零损失）；
        2. 守护进程长时间无推理活动时释放 RapidOCR 单例，把约 100MB+ 内存归还系统。
        """
        now = time.monotonic() if now is None else now
        evicted = 0
        idle = [a for a in self.actors.values() if not a.busy]
        for actor in idle:
            if now - actor.last_active > self.idle_evict_sec:
                self.actors.pop(actor.session_id, None)
                evicted += 1
        overflow = len(self.actors) - self.max_cached_sessions
        if overflow > 0:
            for actor in sorted((a for a in self.actors.values() if not a.busy), key=lambda a: a.last_active)[:overflow]:
                self.actors.pop(actor.session_id, None)
                evicted += 1

        released_ocr = 0
        if not any(a.busy for a in self.actors.values()) and now - self._last_turn_activity > self.ocr_idle_release_sec:
            try:
                from packages.doc_engine import parser as _parser

                with _parser._OCR_LOCK:
                    if _parser._SINGLE_OCR is not None:
                        _parser._SINGLE_OCR = None
                        released_ocr = 1
                if released_ocr:
                    gc.collect()
            except Exception:
                pass
        return {"evicted": evicted, "released_ocr": released_ocr}

    async def _janitor_loop(self, interval: float = 60.0) -> None:
        """后台定时巡检协程。"""
        while not self._shutdown.is_set():
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=interval)
            except asyncio.TimeoutError:
                self.janitor_tick()

    async def shutdown(self) -> None:
        """优雅停机：取消全部会话（含子进程整树回收）并关闭共享连接池。"""
        if self._shutdown.is_set():
            return
        self._shutdown.set()
        await asyncio.gather(*(self._cancel_session(sid, wait_timeout=3.0) for sid in list(self.actors)), return_exceptions=True)
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            except Exception:
                pass
            self._http_client = None

    async def serve(self, inbox: asyncio.Queue[dict[str, Any] | None]) -> None:
        """主服务循环：持续消费控制帧，收到 shutdown 或宿主断开（None）后退出。"""
        janitor = asyncio.create_task(self._janitor_loop())
        try:
            while not self._shutdown.is_set():
                frame = await inbox.get()
                if frame is None:
                    # 宿主进程已退出（stdin EOF）：主动清理，防止守护进程沦为孤儿
                    await self.shutdown()
                    break
                await self.handle_frame(frame)
        finally:
            janitor.cancel()


def _prewarm_modules() -> None:
    """启动时预导入重型依赖，把冷启动开销一次性前置到 daemon.ready 之前。"""
    import runtime.orchestrator  # noqa: F401

    try:
        import packages.doc_engine.parser  # noqa: F401
        import packages.doc_engine.docx_builder  # noqa: F401
    except Exception:
        pass


async def run_daemon_stdio(project_root: Path, protocol_stdout: IO[str]) -> int:
    """
    以 stdin/stdout NDJSON 管道启动常驻守护进程。

    注意：必须在主线程完成 `_prewarm_modules()` 后再进入事件循环，
    严禁在后台 `threading.Thread` 中并发导入 Windows C 扩展（如 OpenMP/ONNX/PDF 引擎），否则会触发 Windows LoaderLock 死锁。
    """
    writer = FrameWriter(stream=protocol_stdout)
    started = time.perf_counter()
    _prewarm_modules()
    daemon = RuntimeDaemon(project_root, writer)

    loop = asyncio.get_running_loop()
    inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def _reader() -> None:
        """独立线程逐行读取 stdin（使用 readline 避免块缓冲延迟），投递至主事件循环。"""
        while True:
            raw = sys.stdin.readline()
            if not raw:
                break
            line = raw.strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if isinstance(frame, dict):
                loop.call_soon_threadsafe(inbox.put_nowait, frame)
        loop.call_soon_threadsafe(inbox.put_nowait, None)

    threading.Thread(target=_reader, name="mayi-daemon-stdin", daemon=True).start()
    writer.write({
        "op": "daemon.ready",
        "pid": __import__("os").getpid(),
        "pythonVersion": sys.version.split()[0],
        "protocolVersion": PROTOCOL_VERSION,
        "warmupMs": round((time.perf_counter() - started) * 1000),
    })
    await daemon.serve(inbox)
    return 0

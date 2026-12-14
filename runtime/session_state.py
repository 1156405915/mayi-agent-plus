"""会话跨轮次检查点持久化、中断工具调用自愈、零损耗上下文压缩与超大工具输出溢出落盘管理。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentscope.memory import InMemoryMemory
from agentscope.message import Msg

MAX_INLINE_TOOL_CHARS = 14_000
INLINE_PREVIEW_CHARS = 10_000
MEMORY_COMPACT_TRIGGER_CHARS = 56_000


def spill_large_tool_output(
    workspace_dir: Path,
    tool_name: str,
    call_id: str,
    value: Any,
    max_inline_chars: int = MAX_INLINE_TOOL_CHARS,
) -> tuple[str, bool]:
    """
    当工具返回 JSON 字符串超过内联阈值时，自动将完整原文写入 `.workspace/.tool_outputs/`，
    并向模型返回合法精简的 JSON 信封（附带预览与文件路径），避免硬截断造成非法 JSON 或撑爆上下文窗口。
    """
    serialized = json.dumps(value, ensure_ascii=False)
    if len(serialized) <= max_inline_chars:
        return serialized, False

    out_dir = workspace_dir / ".workspace" / ".tool_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    rel_file = f".workspace/.tool_outputs/{tool_name}_{call_id[:8]}.json"
    full_path = workspace_dir / rel_file
    full_path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

    envelope = {
        "_spilled_to_file": True,
        "tool": tool_name,
        "total_characters": len(serialized),
        "saved_output_file": rel_file,
        "hint": (
            f"工具返回内容较长（共 {len(serialized)} 字符），完整结果已无损保存至 `{rel_file}`。"
            "下方为前段预览；如需查阅后续条目，请对该文件调用 `read_lines` 或 `search_text(scope='workspace')`。"
        ),
        "preview": serialized[:INLINE_PREVIEW_CHARS],
    }
    return json.dumps(envelope, ensure_ascii=False), True


async def reconcile_interrupted_tools(memory: InMemoryMemory) -> int:
    """
    扫描恢复出的会话记忆：若上一轮因用户点击“停止任务”或进程中断遗留了未闭合的 `tool_use` 块，
    自动补齐对应的 `tool_result` 系统回执，防止 OpenAI/DeepSeek 接口因 tool_call 配对缺失报 400 错误。
    """
    messages = await memory.get_memory()
    completed_ids = {
        block.get("id")
        for msg in messages
        for block in msg.get_content_blocks("tool_result")
        if isinstance(block, dict) and block.get("id")
    }
    pending_uses = [
        block
        for msg in messages
        for block in msg.get_content_blocks("tool_use")
        if isinstance(block, dict) and block.get("id") and block.get("id") not in completed_ids
    ]
    if not pending_uses:
        return 0

    recovery_blocks = [
        {
            "type": "tool_result",
            "id": block["id"],
            "name": block.get("name", "unknown_tool"),
            "output": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "interrupted",
                            "note": "上一轮任务在此工具执行期间被中断，请先检查工作区已有文件状态再继续，避免重复执行已完成的工作。",
                        },
                        ensure_ascii=False,
                    ),
                }
            ],
        }
        for block in pending_uses
    ]
    await memory.add(Msg("system", recovery_blocks, "system"))
    return len(pending_uses)


def _is_real_user_msg(msg: Msg) -> bool:
    """判断消息是否为真实用户输入（排除多模态图像提升产生的 `<system-info>` 伪用户消息）。"""
    if msg.role != "user":
        return False
    if isinstance(msg.content, str):
        txt = msg.content
    else:
        txt = msg.get_text_content() or ""
    return not txt.startswith("<system-info>The following are the image contents")


def prune_historical_thinking_blocks(messages: list[Msg]) -> int:
    """
    剥离历史已完成用户回合（最后一条真实 `user` 消息之前）中遗留的 `thinking` 慢思考块：
    - 按 DeepSeek / R1 多轮规范，已完成旧回合的 `reasoning_content` 绝不跨回合回传模型；
    - 及时清理可防止数万字无效历史思考链长期淤积在 `InMemoryMemory` 与 `checkpoint.json` 中虚占上下文阈值；
    - 当前正在执行的回合（`idx > last_real_user_idx`）内的 `thinking` 块 100% 原样保留，确保多步工具调用与中断续跑零报错。
    """
    last_real_user_idx = -1
    for idx, m in enumerate(messages):
        if _is_real_user_msg(m):
            last_real_user_idx = idx

    if last_real_user_idx <= 0:
        return 0

    pruned_count = 0
    for idx in range(last_real_user_idx):
        msg = messages[idx]
        if not isinstance(msg.content, list):
            continue
        has_thinking = any(isinstance(b, dict) and b.get("type") == "thinking" for b in msg.content)
        if not has_thinking:
            continue
        kept = [b for b in msg.content if not (isinstance(b, dict) and b.get("type") == "thinking")]
        pruned_count += len(msg.content) - len(kept)
        msg.content = kept if kept else [{"type": "text", "text": ""}]
    return pruned_count


def _fold_value_recursive(
    val: Any,
    tool_name: str,
    target_path_hint: str | None,
    field_threshold: int = 360,
    depth: int = 0,
) -> tuple[Any, bool]:
    """递归折叠工具入参字典/列表中的超大字符串字段，严格维持原 JSON 键名与数据类型合法。"""
    if isinstance(val, str):
        if len(val) <= field_threshold:
            return val, False
        loc_note = f"，最新内容已落盘 `{target_path_hint}`，可调 read_lines 查阅" if target_path_hint else ""
        preview = val[:120].replace("\n", " ")
        folded = f"[历史工具 `{tool_name}` 大参数已折叠（原长 {len(val)} 字符{loc_note}）] 摘要: {preview}..."
        return folded, True

    if depth >= 3:
        return val, False

    if isinstance(val, dict):
        local_hint = (
            str(val.get("path") or val.get("output_file") or "")
            or target_path_hint
            or None
        )
        new_dict: dict[str, Any] = {}
        changed = False
        for k, v in val.items():
            # 路径、角色、ID、脚本路径等关键定位元数据永不折叠
            if k in ("path", "script_path", "output_file", "id", "role", "skill_id", "kind", "scope"):
                new_dict[k] = v
                continue
            nv, c = _fold_value_recursive(v, tool_name, local_hint, field_threshold, depth + 1)
            new_dict[k] = nv
            changed = changed or c
        return (new_dict if changed else val), changed

    if isinstance(val, list):
        new_list: list[Any] = []
        changed = False
        for item in val:
            ni, c = _fold_value_recursive(item, tool_name, target_path_hint, field_threshold, depth + 1)
            new_list.append(ni)
            changed = changed or c
        return (new_list if changed else val), changed

    return val, False


async def compact_memory_if_needed(
    memory: InMemoryMemory,
    trigger_chars: int = MEMORY_COMPACT_TRIGGER_CHARS,
    keep_recent_messages: int = 10,
    mounted_skills: set[str] | list[str] | None = None,
) -> bool:
    """
    确定性零损耗上下文窗口瘦身：
    1. 先无损剥离历史已完成用户回合中不再回传的 `thinking` 思考链块，避免虚占字符预算；
    2. 当累计记忆字符数仍超过阈值时，保留最近 `keep_recent_messages` 条消息 100% 不动，
       对更早轮次同时折叠超大 `tool_result` 输出与超大 `tool_use.input` 入参（如 `write_workspace_file` 整章正文、
       `edit_workspace_file` 替换长段、`run_python` 内联长脚本），严格保持 `tool_use` / `tool_result` ID 配对与入参 Schema 合法；
    3. 对已在系统提示词（System Prompt）常驻挂载的技能，折叠旧轮次重复的 `load_skill_detail` 长说明（仅保留脚本路径速查）。
    """
    messages = await memory.get_memory()
    pruned_thinking = prune_historical_thinking_blocks(messages)
    if len(messages) <= keep_recent_messages:
        return pruned_thinking > 0

    def _msg_chars(m: Msg) -> int:
        if isinstance(m.content, str):
            return len(m.content)
        return len(json.dumps(m.content, ensure_ascii=False))

    total_chars = sum(_msg_chars(m) for m in messages)
    if total_chars <= trigger_chars:
        return pruned_thinking > 0

    mounted_set = set(mounted_skills or ())
    cutoff = len(messages) - keep_recent_messages
    compacted_any = pruned_thinking > 0

    for idx in range(cutoff):
        msg = messages[idx]
        if not isinstance(msg.content, list):
            continue
        new_blocks = []
        changed_this_msg = False
        for block in msg.content:
            if not isinstance(block, dict):
                new_blocks.append(block)
                continue

            btype = block.get("type")
            if btype == "tool_use":
                t_name = str(block.get("name") or "")
                raw_inp = block.get("input")
                if isinstance(raw_inp, dict):
                    inp_str = json.dumps(raw_inp, ensure_ascii=False)
                    if len(inp_str) > 700:
                        folded_inp, did_fold = _fold_value_recursive(raw_inp, t_name, None)
                        if did_fold:
                            new_blocks.append({**block, "input": folded_inp})
                            changed_this_msg = True
                            compacted_any = True
                            continue
                new_blocks.append(block)
                continue

            if btype == "tool_result":
                t_name = str(block.get("name") or "")
                raw_out = block.get("output")
                out_str = json.dumps(raw_out, ensure_ascii=False) if not isinstance(raw_out, str) else raw_out
                if t_name == "load_skill_detail":
                    # 若该技能尚未常驻挂载到本轮 System Prompt，绝不折叠以防当轮失忆；若已常驻挂载则折叠重复正文、保留脚本字典
                    already_mounted = bool(mounted_set) and any(f'"skill_id": "{sid}"' in out_str or sid in out_str[:300] for sid in mounted_set)
                    if not already_mounted or len(out_str) <= 1200:
                        new_blocks.append(block)
                        continue
                    short_skill_note = (
                        f"[技能规程已常驻挂载于当前 System Prompt 中，历史重复加载回执已折叠（原长 {len(out_str)} 字符）] "
                        f"头部摘要: {out_str[:420]}..."
                    )
                    new_blocks.append({
                        **block,
                        "output": [{"type": "text", "text": short_skill_note}],
                    })
                    changed_this_msg = True
                    compacted_any = True
                    continue

                if len(out_str) > 900:
                    short_note = (
                        f"[历史工具 `{t_name}` 输出已折叠释放上下文（原长 {len(out_str)} 字符）；"
                        f"工作区文件仍在磁盘可随时重读] 摘要预览: {out_str[:320]}..."
                    )
                    new_blocks.append({
                        **block,
                        "output": [{"type": "text", "text": short_note}],
                    })
                    changed_this_msg = True
                    compacted_any = True
                    continue

            new_blocks.append(block)
        if changed_this_msg:
            msg.content = new_blocks

    return compacted_any


def build_source_switch_notice(old_dir: str, new_dir: str) -> str:
    """生成“只读资料目录已切换”系统事件文本，提示模型工作区成果仍有效、但新目录需重新感知。"""
    return (
        f"[系统事件] 当前会话绑定的只读参考资料目录已由 `{old_dir}` 切换为 `{new_dir}`。"
        "此前工作区已落盘的草稿、规划文件与已加载的技能规程依然有效；"
        "但旧目录中的源文件路径不再可用，如需查阅新目录资料，请重新调用 scan_directory 或 ingest_documents。"
    )

class SessionStateManager:
    """负责 `.workspace/.state/checkpoint.json` 的原子化保存、损坏回退恢复与已加载技能追踪。"""

    def __init__(self, workspace_dir: Path):
        self.state_dir = workspace_dir.resolve() / ".workspace" / ".state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = self.state_dir / "checkpoint.json"
        self.backup_path = self.state_dir / "checkpoint.backup.json"

    def load(self, current_source_dir: str) -> dict[str, Any] | None:
        """
        读取最新检查点（主文件损坏时自动回退 `.backup.json`）。

        阶段一改造：切换源资料目录时不再丢弃整份检查点（此前会连同工具历史与已加载技能一起清零），
        而是照常返回并附带 `source_changed_from` 字段，由编排器向记忆注入显式的目录切换系统事件。
        """
        for candidate in (self.checkpoint_path, self.backup_path):
            if not candidate.is_file():
                continue
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("memory"), dict):
                    continue
                saved_dir = data.get("source_directory")
                data["source_changed_from"] = (
                    saved_dir if saved_dir and saved_dir != current_source_dir else None
                )
                return data
            except (OSError, ValueError, TypeError):
                continue
        return None

    def save(
        self,
        source_directory: str,
        memory: InMemoryMemory,
        loaded_skills: list[str],
        cognitive_steps: list[dict[str, str]],
    ) -> None:
        """先剥离已完成旧回合冗余思考链，备份上一版有效检查点，再通过临时文件原子替换写入最新会话记忆与五步进度。"""
        # 同步清理 memory.content（AgentScope 内部为 (Msg, marks) 元组列表）中已完成历史用户回合的 thinking 块，防止 checkpoint.json 跨轮无限膨胀
        raw_entries = getattr(memory, "content", None)
        if isinstance(raw_entries, list):
            unwrapped = [
                (entry[0] if isinstance(entry, tuple) and entry else entry)
                for entry in raw_entries
            ]
            msg_list = [m for m in unwrapped if isinstance(m, Msg)]
            prune_historical_thinking_blocks(msg_list)

        payload = {
            "version": 1,
            "source_directory": source_directory,
            "loaded_skills": sorted(set(loaded_skills)),
            "cognitive_steps": cognitive_steps,
            "memory": memory.state_dict(),
        }
        encoded = json.dumps(payload, ensure_ascii=False)
        if self.checkpoint_path.is_file():
            try:
                self.backup_path.write_bytes(self.checkpoint_path.read_bytes())
            except OSError:
                pass
        tmp_path = self.state_dir / "checkpoint.tmp"
        tmp_path.write_text(encoded, encoding="utf-8")
        tmp_path.replace(self.checkpoint_path)

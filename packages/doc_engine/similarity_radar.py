"""合肥“青天大模型”六维防雷同查重、冷启动反八股同质化与异常一致雷达监测引擎。

法规与技术依据：
1. 《中华人民共和国招标投标法实施条例》第四十条第（四）项（投标文件异常一致认定）；
2. 国家发改委等八部门《关于加快招标投标领域人工智能推广应用的实施意见》（发改法规〔2026〕195号）；
3. 合肥市公管局《合肥公共资源交易大模型开发建设与应用管理暂行办法》（合公信〔2025〕82号及2026修订版）。

核心特性（兼容“0 历史标书冷启动”与“多项目历史指纹库演进”双场景）：
- 第 0 层：保留原始行号偏移的三级法定公共语料白名单剥离（国行地标全称 + 当前项目招标/清单动态公共池）；
- 维度 1：纵向跨项目 5-gram Winnowing 指纹 + 250 字滑窗峰值包含度 (C_max) + ≥26 字长句 Dice 碰撞定位；
- 维度 2：去参数句法骨架相似度（槽位归一化 + 结构 3-gram 余弦相似度，拦截“换路名/换数字”套模板）；
- 维度 3：无历史库冷启动保护——内置公网高频套话模板指纹库、AIGC 同质化八股骨架嗅探与同标书跨章自抄袭检测；
- 维度 4：跨项目“幽灵实体残留”（旧路名/旧项目编号/旧业主名）与工程“同错词典”（混泥土等）零容忍猎杀；
- 维度 5：配图 64-bit 差值感知哈希（dHash）视觉防撞车监测；
- 支持 `project_key` 同项目多轮重修自动豁免、终审自动归档及外部历史 `.docx/.pdf/.md` 一键导库。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image

from .file_concurrency import atomic_write_text, exclusive_file_lock

# ---------------------------------------------------------------------------
# 1. 法定公共语料白名单、冷启动公网烂大街模板库与“同错现象”词典
# ---------------------------------------------------------------------------

BOOK_TITLE_STD_RE = re.compile(
    r"《[^》]{2,42}(?:规范|标准|规程|办法|条例|规定|指南|导则|图集|通知|意见)》"
    r"(?:\s*[（(]?[A-Z]{2,6}(?:/T)?\s*[\d\-—\.]+[）)]?)?"
)

STD_CODE_MASK_RE = re.compile(
    r"(?:GB(?:/T)?|CJJ(?:/T)?|JGJ(?:/T)?|JTG(?:/T)?|DB34(?:/T)?|CJ/T|SL|DL/T|HJ|JTJ|YB/T)\s*[\d\-—\.]+"
    r"(?:\s*[—\-]\s*\d{4})?|"
    r"(?:住建部|建设部)令第\s*\d+\s*号|建办?质〔\d{4}〕\d+号|发改法规〔\d{4}〕\d+号|"
    r"合公信〔\d{4}〕\d+号|合治欠发〔\d{4}〕\d+号"
)

# 冷启动内置“公网高频通用施组母本套话句”（即使本地 bid-vault 为空，也能抓出照搬文库/AI八股段落）
BUILTIN_PUBLIC_BOILERPLATE_SENTENCES: tuple[str, ...] = (
    "本工程施工组织设计严格按照招标文件要求及国家现行施工验收规范进行编制",
    "建立以项目经理为第一责任人的质量安全管理保证体系确保工程一次验收合格",
    "坚持百年大计质量第一的方针严格执行三检制和隐蔽工程验收制度上道工序不合格绝不进入下道工序",
    "实行事前有预防事中有控制事后有总结的全过程闭环动态质量管理机制",
    "组织全体施工人员进行三级安全教育培训特种作业人员必须百分之百持证上岗",
    "合理安排施工工序科学组织流水作业充分利用工作面确保按期保质完成施工任务",
    "选派经验丰富的项目管理团队和施工班组配备性能优良数量充足的施工机械设备",
    "严格落实建筑工地扬尘防治六个百分百要求做到工地周边围挡物料堆放覆盖出入车辆冲洗",
    "加强与建设单位监理单位设计单位及周边社区的沟通协调创造良好的外部施工环境",
    "雨季施工前认真做好现场排水系统规划备足防汛抢险物资确保雨季施工安全顺利进行",
)

# AIGC 高同质化八股骨架特征（当段落完全缺失本项目锚点/精确数值时重点嗅探）
AIGC_FORMULAIC_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"事前[^\n。]{2,35}事中[^\n。]{2,35}事后"),
        "典型 AIGC“事前-事中-事后”空泛三段式套路",
    ),
    (
        re.compile(r"从(?:组织|思想|制度|技术|经济)上[^\n。]{4,60}从(?:组织|思想|制度|技术|经济)上"),
        "典型通用母本“从思想上/组织上/制度上”排比八股",
    ),
    (
        re.compile(r"(?:成立了?以项目经理为组长[^\n。]{6,50}领导小组){1}"),
        "高频同质化“以项目经理为组长的XX领导小组”万金油套话",
    ),
)

# 《招标投标法实施条例》第40条实务高危“同错现象（Shared Errors）”与外行错敏词典
SHARED_ERROR_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"混泥土"), "error", "[同错高危错别字] 误写“混泥土”，法定规范术语必须为“混凝土”"),
    (re.compile(r"沥青混和料"), "error", "[同错高危错别字] 误写“沥青混和料”，规范术语必须为“沥青混合料”"),
    (re.compile(r"硅酸盐水昵|普通硅酸盐水坭"), "error", "[同错高危错别字] 水泥名称存在明显错别字"),
    (
        re.compile(r"(?:DN\s*\d+|管径\s*\d+)[^\n。；;，,]{0,8}m³"),
        "error",
        "[同错常识单位错误] 管道直径或长度误用体积单位 `m³`",
    ),
    (
        re.compile(r"压实度[^\n。；;，,]{0,8}(?:≥|≤)?\s*\d+(?:\.\d+)?\s*MPa"),
        "error",
        "[同错常识单位错误] 压实度指标误用强度单位 `MPa`（应为 `%`）",
    ),
    (
        re.compile(r"终凝后[^\n。；;]{0,12}(?:完成碾压|摊铺|初压)"),
        "error",
        "[同错工艺常识反向] 水稳混合料严禁在水泥“终凝后”摊铺碾压（必须在初凝前完成碾压）",
    ),
    (re.compile(r"洒水养生|覆盖养生|保湿养生"), "warning", "[非标工程口语] 建议将公路旧习惯词“养生”统一为市政国标术语“养护”"),
)

# 分章节差异化雷达红线阈值（A_core 核心个性化区 / B_process 分项工艺区 / C_system 体系保障区）
CHAPTER_CATEGORY_THRESHOLDS: dict[str, dict[str, float]] = {
    "A_core": {
        "label": "A类核心个性化区（概况/重难点/部署/导改/管线/危大）",
        "max_containment": 0.18,
        "max_window_peak": 0.35,
        "max_skeleton_cosine": 0.55,
        "max_dup_sentences": 1,
    },
    "C_system": {
        "label": "C类体系保障高危套话区（质量/安全/文明环保/季节性/应急/劳务）",
        "max_containment": 0.22,
        "max_window_peak": 0.40,
        "max_skeleton_cosine": 0.60,
        "max_dup_sentences": 2,
    },
    "B_process": {
        "label": "B类分项施工工艺区（测量/路基/管道/水稳/沥青/桥涵/房建/机电）",
        "max_containment": 0.25,
        "max_window_peak": 0.45,
        "max_skeleton_cosine": 0.65,
        "max_dup_sentences": 3,
    },
}

GLOBAL_RADAR_THRESHOLDS = {
    "max_global_containment": 0.20,
    "max_global_skeleton_cosine": 0.58,
    "max_total_dup_sentences": 5,
    "max_image_dhash_hamming": 6,
}

PROJECT_CODE_RE = re.compile(r"\b(?:20\d{2}[A-Z]{2,10}\d{3,10}|[A-Z]{2,6}-\d{4}-\d{2,6})\b")
ENTITY_ROAD_RE = re.compile(r"[\u4e00-\u9fff]{2,6}(?:路|街|大道|高架|立交|地块|支路|交口|河|渠|桥|站)")
ENTITY_ORG_RE = re.compile(
    r"[\u4e00-\u9fff]{2,14}(?:重点工程建设管理中心|公共资源交易中心|建设局|住建局|城投|建投|重点局|开发区管委会)"
)
GENERIC_ROADS = {
    "规划支路", "城市支路", "市政道路", "既有道路", "施工道路", "临时道路", "现状道路",
    "城市主干路", "城市次干路", "新建道路", "交叉口", "平交口", "T型交口", "十字交口",
    "机动车道", "非机动车道", "人行道", "施工便道", "消防通道", "周边道路", "相邻地块",
}


# ---------------------------------------------------------------------------
# 2. 路径解析、项目唯一身份识别与动态公共语料构建
# ---------------------------------------------------------------------------


def resolve_bid_vault_dir(workspace_dir: Path | None = None, explicit_vault_dir: Path | None = None) -> Path:
    """
    解析本地历史标书指纹仓库目录：
    1. 显式传入的 `explicit_vault_dir` 最高优先；
    2. 环境变量 `MAYI_BID_VAULT_DIR` 次之；
    3. 若 `workspace_dir` 位于系统临时目录（单元测试沙箱），自动隔离至工作区私有 `.workspace/bid_vault`；
    4. 正式桌面会话默认使用跨会话持久化目录 `~/.mayi-agent-plus/bid-vault`。
    """
    if explicit_vault_dir is not None:
        return Path(explicit_vault_dir).resolve()
    env_dir = os.environ.get("MAYI_BID_VAULT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    if workspace_dir is not None:
        ws_resolved = workspace_dir.resolve()
        tmp_root = Path(tempfile.gettempdir()).resolve()
        if ws_resolved.is_relative_to(tmp_root):
            return ws_resolved / ".workspace" / "bid_vault"
    return (Path.home() / ".mayi-agent-plus" / "bid-vault").resolve()


def extract_project_identity(workspace_dir: Path | None, fallback_title: str = "") -> dict[str, Any]:
    """
    从 `00-facts.md`、`01-requirements.md` 提取当前项目唯一标识 `project_key` 及专属实体集合。
    用于：
    1. 同一项目多轮迭代重修时豁免与自身上一版指纹误撞；
    2. 构建跨项目“幽灵实体残留”反向核查基准；
    3. 派生确定性的企业施工风格与配图拓扑变体种子 `style_variant_seed`。
    """
    codes: list[str] = []
    roads: set[str] = set()
    orgs: set[str] = set()
    project_name = fallback_title.strip()
    tender_phrases: set[str] = set()

    if workspace_dir is not None:
        for fname in ("00-facts.md", "01-requirements.md"):
            fp = workspace_dir / fname
            if not fp.is_file():
                continue
            txt = fp.read_text(encoding="utf-8", errors="replace")
            for c in PROJECT_CODE_RE.findall(txt):
                if c not in codes:
                    codes.append(c)
            if not project_name:
                m_name = re.search(r"(?:项目名称|工程名称|标段名称)\s*[:：]\s*([^\n|]+)", txt)
                if m_name:
                    project_name = re.sub(r"[`*_《》\s]", "", m_name.group(1))[:50]
            for r in ENTITY_ROAD_RE.findall(txt):
                if r not in GENERIC_ROADS and not r.startswith(("本工程", "本项目", "该道路", "施工段")):
                    roads.add(r)
            for o in ENTITY_ORG_RE.findall(txt):
                orgs.add(o)
            # 提取招标文件/事实基线中的固定原话短语（12~42字）纳入本项目合法引用白名单
            for seg in re.split(r"[\n|。；;：:！!（）()]", txt):
                clean_seg = re.sub(r"[`*_#\-\s]+", "", seg)
                if 12 <= len(clean_seg) <= 42 and re.search(r"[\u4e00-\u9fff]{8,}", clean_seg):
                    tender_phrases.add(clean_seg)

    raw_key_basis = codes[0] if codes else (project_name or (workspace_dir.name if workspace_dir else "anonymous_bid"))
    norm_key = re.sub(r"\s+", "", raw_key_basis).upper()
    seed_int = int(hashlib.sha256(norm_key.encode("utf-8")).hexdigest()[:8], 16)

    exclusive_entities = sorted(
        {*(codes[:5]), *(r for r in roads if len(r) >= 3), *(o for o in orgs if len(o) >= 4)}
    )
    return {
        "project_key": norm_key,
        "project_code": codes[0] if codes else "",
        "project_name": project_name or norm_key,
        "exclusive_entities": exclusive_entities,
        "tender_whitelist_phrases": sorted(tender_phrases)[:120],
        "style_variant_seed": seed_int % 3,
    }


def classify_chapter_category(title_or_filename: str) -> str:
    """根据章节标题或文件名识别所属敏感分级（A_core / C_system / B_process）。"""
    txt = title_or_filename
    if re.search(r"(?:概况|重难点|关键技术|部署|总体|导改|交通组织|管线保护|危大|深基坑|高支模)", txt):
        return "A_core"
    if re.search(r"(?:质量|安全|文明|环保|扬尘|绿色|雨季|冬季|冬期|高温|季节|应急|农民工|劳务|维稳)", txt):
        return "C_system"
    return "B_process"


# ---------------------------------------------------------------------------
# 3. 算法核心：白名单剥离、5-gram Winnowing、滑窗包含度、句法骨架与图片 dHash
# ---------------------------------------------------------------------------


def _hash64(text: str) -> int:
    """计算紧凑确定性 64-bit 无符号整数摘要（纯标准库 blake2b，零跨进程随机盐漂移）。"""
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest(), "big")


def strip_public_corpus_keep_lines(raw_text: str, dynamic_phrases: list[str] | None = None) -> list[tuple[int, str]]:
    """
    剥离 Markdown 装饰、表格框线、法定标准全称/编号及当前项目招标公共短语，
    同时严格保留 `(1-based 行号, 清洗后纯技术文本)` 映射，确保后续告警可精确回溯源草稿行号。
    """
    in_code = False
    cleaned_lines: list[tuple[int, str]] = []
    phrases = [p for p in (dynamic_phrases or []) if len(p) >= 12]

    for ln, raw in enumerate(raw_text.splitlines(), start=1):
        s = raw.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not s:
            continue
        if s.startswith(("![", "<!--")) or re.match(r"^\|[\s\-:|]+\|$", s):
            continue
        if re.match(r"^(?:#{1,4}\s+|(?:\*{0,2})(?:表|图)\s*\d+[-.]\d+)", s):
            continue

        # 剥离法定标准全称与标准文号
        masked = BOOK_TITLE_STD_RE.sub(" ", s)
        masked = STD_CODE_MASK_RE.sub(" ", masked)
        # 剔除 Markdown 标记与纯数字表格边框干扰
        masked = re.sub(r"[|*_`#>~]+", " ", masked)
        compact = re.sub(r"\s+", "", masked)
        for ph in phrases:
            if ph in compact:
                compact = compact.replace(ph, "")
        # 仅保留中文与核心字母数字叙述（跳过纯数字参数行）
        chinese_only = "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", compact))
        if len(re.findall(r"[\u4e00-\u9fff]", chinese_only)) >= 6:
            cleaned_lines.append((ln, chinese_only))

    return cleaned_lines


def winnowing_5gram_fingerprints(clean_char_stream: str, k: int = 5, window: int = 4) -> set[int]:
    """
    执行标准 Schleimer Winnowing (k=5, w=4) 局部最小哈希指纹提取算法。
    仅提取纯中文技术实词流（剔除阿拉伯数字变化干扰），兼具毫秒级速度与强抗微调鲁棒性。
    """
    zh_stream = "".join(re.findall(r"[\u4e00-\u9fff]", clean_char_stream))
    n = len(zh_stream)
    if n < k:
        return {_hash64(zh_stream)} if zh_stream else set()

    kgram_hashes = [_hash64(zh_stream[i : i + k]) for i in range(n - k + 1)]
    if len(kgram_hashes) <= window:
        return {min(kgram_hashes)}

    fingerprints: set[int] = set()
    prev_min_idx = -1
    for i in range(len(kgram_hashes) - window + 1):
        win = kgram_hashes[i : i + window]
        # 右侧优先取最小索引以保证标准 Winnowing 密度上界
        rel_idx = window - 1 - win[::-1].index(min(win))
        abs_idx = i + rel_idx
        if abs_idx != prev_min_idx:
            fingerprints.add(kgram_hashes[abs_idx])
            prev_min_idx = abs_idx
    return fingerprints


def peak_window_containment(
    line_entries: list[tuple[int, str]],
    reference_fps: set[int],
    window_chars: int = 250,
    stride_chars: int = 80,
) -> tuple[float, int, str]:
    """
    计算 250 字滑动窗口相对于参考指纹集的最大局部包含度 $C_{\\max}$。
    专门克制“在 5000 字长章中整段复制 300 字老标书却被全章分母稀释”的漏检问题。
    返回 `(peak_ratio, peak_start_line, preview_snippet)`。
    """
    if not line_entries or not reference_fps:
        return 0.0, 1, ""

    # 展开字符流并记录每个字符对应的源行号
    chars: list[str] = []
    char_lines: list[int] = []
    for ln, seg in line_entries:
        zh = "".join(re.findall(r"[\u4e00-\u9fff]", seg))
        chars.extend(zh)
        char_lines.extend([ln] * len(zh))

    total_len = len(chars)
    if total_len < 60:
        return 0.0, line_entries[0][0], ""

    full_zh = "".join(chars)
    if total_len <= window_chars:
        fps = winnowing_5gram_fingerprints(full_zh)
        ratio = len(fps & reference_fps) / max(1, len(fps))
        return round(ratio, 4), char_lines[0], full_zh[:60]

    best_ratio = 0.0
    best_line = char_lines[0]
    best_preview = ""
    for start in range(0, total_len - window_chars + 1, stride_chars):
        chunk = full_zh[start : start + window_chars]
        fps = winnowing_5gram_fingerprints(chunk)
        if not fps:
            continue
        ratio = len(fps & reference_fps) / len(fps)
        if ratio > best_ratio:
            best_ratio = ratio
            best_line = char_lines[start]
            best_preview = chunk[:65]
    return round(best_ratio, 4), best_line, best_preview


def build_syntactic_skeleton_counter(raw_text: str, project_entities: list[str] | None = None) -> dict[str, int]:
    """
    构建“去参数句法骨架”3-gram 词频向量：
    将项目路名/专有名词、标准号、精确工程量数字与单位全部归一化为槽位符，
    提取段落句式组织与动词/连接词骨架，精准识别“只换路名和工程量、照搬整段模板”的串换行为。
    """
    txt = BOOK_TITLE_STD_RE.sub("§", raw_text)
    txt = STD_CODE_MASK_RE.sub("§", txt)
    for ent in sorted(project_entities or [], key=len, reverse=True):
        if len(ent) >= 2:
            txt = txt.replace(ent, "¤")
    # 将日期节点、数值及工程单位全部折叠为统一槽位 `#`
    txt = re.sub(r"\bD\d{1,4}(?:\s*[—\-~～]\s*D\d{1,4})?\b", "#", txt)
    txt = re.sub(
        r"(?:≥|≤|±|>|<)?\s*\d+(?:\.\d+)?\s*(?:%|‰|MPa|kPa|mm|cm|m³|m²|m|km|℃|dB|h|min|d|t|kW|台|套|座|人|处)?",
        "#",
        txt,
    )
    skeleton = "".join(re.findall(r"[\u4e00-\u9fff§¤#，。；：]", txt))
    if len(skeleton) < 12:
        return {}
    grams = [skeleton[i : i + 3] for i in range(len(skeleton) - 2)]
    # 保留最高频前 220 个结构 3-gram 控制索引体积且保持高区分度
    return dict(Counter(grams).most_common(220))


def cosine_counter_similarity(vec_a: dict[str, int], vec_b: dict[str, int]) -> float:
    """计算两个稀疏特征计数向量的 L2 余弦相似度 $\\cos\\theta \\in [0, 1]$。"""
    if not vec_a or not vec_b:
        return 0.0
    common = set(vec_a) & set(vec_b)
    if not common:
        return 0.0
    dot = sum(vec_a[k] * vec_b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return round(dot / (norm_a * norm_b), 4)


def extract_long_sentences(raw_text: str, dynamic_phrases: list[str] | None = None, min_zh_len: int = 26) -> list[dict[str, Any]]:
    """切分章节内长度 ≥26 个汉字的技术措施实义长句（剔除标题、表头与法定标准名），用于精确行号碰撞定位。"""
    results: list[dict[str, Any]] = []
    in_code = False
    phrases = [p for p in (dynamic_phrases or []) if len(p) >= 12]

    for ln, raw_line in enumerate(raw_text.splitlines(), start=1):
        s = raw_line.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not s or s.startswith(("![", "<!--", "|", "#")):
            continue
        if re.match(r"^(?:\*{0,2})(?:表|图)\s*\d+[-.]\d+", s):
            continue

        # 去除列表前缀与粗体星号
        body = re.sub(r"^(?:[-*+]\s+|\d+\.\s+)", "", s)
        body = re.sub(r"\*{1,2}", "", body)
        for clause in re.split(r"[。；;！!\n]", body):
            masked = BOOK_TITLE_STD_RE.sub("", clause)
            masked = STD_CODE_MASK_RE.sub("", masked)
            zh_clean = "".join(re.findall(r"[\u4e00-\u9fff]", masked))
            for ph in phrases:
                zh_clean = zh_clean.replace("".join(re.findall(r"[\u4e00-\u9fff]", ph)), "")
            if len(zh_clean) >= min_zh_len:
                results.append({
                    "line": ln,
                    "raw": clause.strip()[:120],
                    "zh": zh_clean,
                })
    return results


def sentence_dice_similarity(zh_a: str, zh_b: str) -> float:
    """计算两句纯中文串的字符二元组 Dice 相似度（兼具字面查重与局部改词容错）。"""
    if zh_a == zh_b:
        return 1.0
    if len(zh_a) < 4 or len(zh_b) < 4:
        return 0.0
    # 长度相差悬殊时快速剪枝
    if min(len(zh_a), len(zh_b)) / max(len(zh_a), len(zh_b)) < 0.55:
        return 0.0
    bg_a = Counter(zh_a[i : i + 2] for i in range(len(zh_a) - 1))
    bg_b = Counter(zh_b[i : i + 2] for i in range(len(zh_b) - 1))
    overlap = sum(min(bg_a[k], bg_b[k]) for k in (bg_a.keys() & bg_b.keys()))
    total = sum(bg_a.values()) + sum(bg_b.values())
    return round((2.0 * overlap) / max(1, total), 4)


def compute_image_dhash_64(image_path: Path) -> str:
    """计算配图 64-bit 差值感知哈希（9x8 灰度水平梯度指纹，16 位十六进制字符串）。"""
    with Image.open(image_path) as im:
        gray = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
        raw_px = gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata()
        pixels = list(raw_px)
    bits = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return f"{bits:016x}"


def hamming_distance_hex64(h1: str, h2: str) -> int:
    """计算两个 64-bit 十六进制感知哈希的海明距离（0~64，越小代表构图轮廓越雷同）。"""
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except ValueError:
        return 64


# ---------------------------------------------------------------------------
# 4. 本地历史标书指纹仓库（bid-vault）读写、归档与外部老标书批量导入
# ---------------------------------------------------------------------------


def _project_shard_path(vault_dir: Path, project_key: str) -> Path:
    """按 `project_key` 生成一项目一文件的独立分片路径（`bid-vault/projects/<slug>_<hash>.json`），避免单大文件并发冲突。"""
    safe_slug = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "_", project_key).strip("_")[:48] or "project"
    digest = hashlib.sha256(project_key.encode("utf-8")).hexdigest()[:12]
    return vault_dir / "projects" / f"{safe_slug}_{digest}.json"


def load_bid_vault(vault_dir: Path) -> dict[str, Any]:
    """
    加载 `bid-vault` 历史项目指纹库：
    - 兼容读取旧版/汇总 `index.json`；
    - 自动叠加 `bid-vault/projects/*.json` 分片目录（一项目一文件权威源），若不存在任何记录则返回空结构。
    """
    projects: dict[str, Any] = {}
    idx_file = vault_dir / "index.json"
    if idx_file.is_file():
        try:
            data = json.loads(idx_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("projects"), dict):
                projects.update(data["projects"])
        except (OSError, json.JSONDecodeError):
            pass

    shards_dir = vault_dir / "projects"
    if shards_dir.is_dir():
        for shard_fp in sorted(shards_dir.glob("*.json")):
            try:
                entry = json.loads(shard_fp.read_text(encoding="utf-8"))
                if isinstance(entry, dict) and isinstance(entry.get("project_key"), str) and entry["project_key"]:
                    projects[entry["project_key"]] = entry
            except (OSError, json.JSONDecodeError):
                continue

    return {"version": 2, "projects": projects}


def archive_project_to_vault(
    draft_files: list[Path],
    workspace_dir: Path | None = None,
    title: str = "",
    vault_dir: Path | None = None,
    source_tag: str = "compiled_deliverable",
) -> dict[str, Any]:
    """
    将终审达标的标书（或手工导入的历史标书/通用母本）提取多维特征归档入库：
    存储 5-gram 指纹集、去参数句法骨架向量、长句摘要池、专属项目实体词表与配图 dHash。
    """
    target_vault = resolve_bid_vault_dir(workspace_dir=workspace_dir, explicit_vault_dir=vault_dir)
    target_vault.mkdir(parents=True, exist_ok=True)

    identity = extract_project_identity(workspace_dir, fallback_title=title)
    pkey = identity["project_key"]
    dyn_phrases = identity["tender_whitelist_phrases"]
    proj_entities = identity["exclusive_entities"]

    chapters_entry: list[dict[str, Any]] = []
    all_fps: set[int] = set()
    global_skeleton: Counter[str] = Counter()

    for fp in sorted(draft_files, key=lambda p: p.name):
        raw = fp.read_text(encoding="utf-8", errors="replace")
        h1_m = re.search(r"^#\s+(.+)$", raw, flags=re.MULTILINE)
        ch_title = h1_m.group(1).strip() if h1_m else fp.stem
        line_entries = strip_public_corpus_keep_lines(raw, dynamic_phrases=dyn_phrases)
        clean_joined = "".join(seg for _, seg in line_entries)
        fps = winnowing_5gram_fingerprints(clean_joined)
        all_fps.update(fps)

        skel = build_syntactic_skeleton_counter(raw, project_entities=proj_entities)
        global_skeleton.update(skel)
        sents = extract_long_sentences(raw, dynamic_phrases=dyn_phrases)

        chapters_entry.append({
            "file": fp.name,
            "title": ch_title,
            "category": classify_chapter_category(f"{fp.name} {ch_title}"),
            "fingerprints": [f"{x:016x}" for x in sorted(fps)],
            "skeleton_vec": skel,
            "sentences": [{"zh": s["zh"], "raw": s["raw"]} for s in sents[:120]],
        })

    image_hashes: list[dict[str, str]] = []
    if workspace_dir is not None and (workspace_dir / "assets").is_dir():
        for png in sorted((workspace_dir / "assets").glob("*.png")):
            if png.name.startswith("_"):
                continue
            try:
                image_hashes.append({
                    "name": png.name,
                    "dhash": compute_image_dhash_64(png),
                })
            except Exception:
                continue

    project_entry = {
        "project_key": pkey,
        "project_name": title.strip() or identity["project_name"],
        "project_code": identity["project_code"],
        "source_tag": source_tag,
        "archived_at": int(time.time()),
        "exclusive_entities": proj_entities,
        "global_fingerprints": [f"{x:016x}" for x in sorted(all_fps)],
        "global_skeleton_vec": dict(global_skeleton.most_common(300)),
        "chapters": chapters_entry,
        "images": image_hashes,
    }

    # 1. 先以原子替换写入项目独占分片文件（无锁零争用，彻底消除跨会话并发 Lost Update）
    shard_fp = _project_shard_path(target_vault, pkey)
    atomic_write_text(shard_fp, json.dumps(project_entry, ensure_ascii=False, indent=2))

    # 2. 在跨进程排他锁内重读合并全部分片并原子更新汇总 index.json，保持向后兼容
    idx_path = target_vault / "index.json"
    with exclusive_file_lock(idx_path):
        vault_data = load_bid_vault(target_vault)
        vault_data["projects"][pkey] = project_entry
        atomic_write_text(idx_path, json.dumps(vault_data, ensure_ascii=False, indent=2))

    return {
        "vault_dir": str(target_vault),
        "archived_project_key": pkey,
        "total_projects_in_vault": len(vault_data["projects"]),
        "fingerprint_count": len(all_fps),
        "image_count": len(image_hashes),
    }


def import_historical_bids_to_vault(
    import_path: Path,
    vault_dir: Path | None = None,
    source_tag: str = "historical_import",
) -> dict[str, Any]:
    """
    支持用户随时将公司过往已投/未中标 `.docx`、`.pdf`、`.md` 标书或集团通用母本批量导入 `bid-vault`（可选增强，不强制要求预置）。
    """
    from .parser import parse_single_file

    import_path = Path(import_path).resolve()
    target_vault = resolve_bid_vault_dir(explicit_vault_dir=vault_dir)
    candidates: list[Path] = []
    if import_path.is_file():
        candidates = [import_path]
    elif import_path.is_dir():
        for ext in ("*.docx", "*.pdf", "*.md"):
            candidates.extend(sorted(import_path.rglob(ext)))

    imported: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        for idx, doc_fp in enumerate(candidates):
            if doc_fp.name.startswith("~$"):
                continue
            stage_ws = tmp_root / f"imp_{idx}"
            (stage_ws / "drafts").mkdir(parents=True, exist_ok=True)
            if doc_fp.suffix.lower() == ".md":
                md_text = doc_fp.read_text(encoding="utf-8", errors="replace")
            else:
                parsed_root = stage_ws / ".workspace" / "parsed"
                parsed = parse_single_file(doc_fp, parsed_root, enable_ocr=False)
                rel_md = str(parsed.get("parsed_markdown") or "")
                full_md = (stage_ws / rel_md) if rel_md else Path("")
                md_text = full_md.read_text(encoding="utf-8", errors="replace") if full_md.is_file() else ""
            if len(re.sub(r"\s+", "", md_text)) < 40:
                continue
            # 提取文档内可能出现的道路/项目编号写入临时 00-facts.md 以同步沉淀幽灵实体黑名单
            (stage_ws / "00-facts.md").write_text(md_text[:6000], encoding="utf-8")
            ch_md = stage_ws / "drafts" / f"01-{doc_fp.stem}.md"
            ch_md.write_text(md_text, encoding="utf-8")
            res = archive_project_to_vault(
                draft_files=[ch_md],
                workspace_dir=stage_ws,
                title=doc_fp.stem,
                vault_dir=target_vault,
                source_tag=source_tag,
            )
            imported.append({"file": doc_fp.name, "project_key": res["archived_project_key"]})

    return {
        "status": "succeeded",
        "vault_dir": str(target_vault),
        "imported_count": len(imported),
        "imported": imported,
    }


# ---------------------------------------------------------------------------
# 5. 六维防雷同与冷启动反同质化扫描主入口
# ---------------------------------------------------------------------------


def run_similarity_radar(
    draft_files: list[Path],
    workspace_dir: Path | None = None,
    vault_dir: Path | None = None,
) -> dict[str, Any]:
    """
    执行青天“六维防雷同查重与异常一致雷达监测”：
    - 当 `bid-vault` 为空（0 历史标书冷启动）时：全量运行内置公网母本撞车检测、AIGC 同质化八股骨架嗅探、
      同标书跨章节自我复制粘贴检查、以及“同错词典”错敏词猎杀；
    - 当 `bid-vault` 含其他历史项目时：叠加运行跨项目 5-gram Winnowing、250字滑窗峰值包含度、
      去参数句法骨架余弦比对、≥26字雷同长句定位、跨项目幽灵实体零容忍拦截与配图 64-bit dHash 查重。
    """
    target_vault = resolve_bid_vault_dir(workspace_dir=workspace_dir, explicit_vault_dir=vault_dir)
    vault_data = load_bid_vault(target_vault)
    identity = extract_project_identity(workspace_dir)
    current_pkey = identity["project_key"]
    dyn_phrases = identity["tender_whitelist_phrases"]
    curr_entities = set(identity["exclusive_entities"])

    other_projects = {
        k: v for k, v in vault_data.get("projects", {}).items() if k != current_pkey
    }
    cold_start_mode = len(other_projects) == 0

    blocking_issues: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if not draft_files:
        return {
            "passed_similarity": True,
            "cold_start_mode": cold_start_mode,
            "project_key": current_pkey,
            "vault_compared_projects": 0,
            "max_global_containment": 0.0,
            "max_global_skeleton_cosine": 0.0,
            "blocking_issues": [],
            "warnings": [],
            "chapter_reports": [],
        }

    # 构建所有历史其他项目的专属幽灵实体黑名单（排除当前项目合法实体与通用词）
    ghost_entity_owners: dict[str, str] = {}
    for h_key, h_proj in other_projects.items():
        h_name = str(h_proj.get("project_name") or h_key)
        for ent in h_proj.get("exclusive_entities") or []:
            if ent not in curr_entities and ent not in GENERIC_ROADS and len(ent) >= 3:
                ghost_entity_owners.setdefault(ent, h_name)

    builtin_boilerplate_zh = ["".join(re.findall(r"[\u4e00-\u9fff]", s)) for s in BUILTIN_PUBLIC_BOILERPLATE_SENTENCES]

    curr_chapters: list[dict[str, Any]] = []
    all_curr_fps: set[int] = set()
    global_curr_skeleton: Counter[str] = Counter()
    cold_start_boilerplate_hits = 0
    intra_doc_dup_sentences = 0

    # 第一遍：解析各章特征 + 执行冷启动公网套话嗅探 + 同错词典检查 + 幽灵实体猎杀
    for fp in sorted(draft_files, key=lambda p: p.name):
        rel_name = (
            fp.resolve().relative_to(workspace_dir.resolve()).as_posix()
            if workspace_dir and fp.resolve().is_relative_to(workspace_dir.resolve())
            else fp.name
        )
        raw = fp.read_text(encoding="utf-8", errors="replace")
        h1_m = re.search(r"^#\s+(.+)$", raw, flags=re.MULTILINE)
        ch_title = h1_m.group(1).strip() if h1_m else fp.stem
        category = classify_chapter_category(f"{fp.name} {ch_title}")

        # 1) 跨项目幽灵实体残留零容忍猎杀
        for ln, line_txt in enumerate(raw.splitlines(), start=1):
            for ghost_ent, owner_proj in ghost_entity_owners.items():
                if ghost_ent in line_txt:
                    blocking_issues.append({
                        "file": rel_name,
                        "line": ln,
                        "severity": "error",
                        "message": (
                            f"[青天防雷同致命红线·跨项目幽灵残留] 第 {ln} 行检出历史项目《{owner_proj}》的专属名称/编号 `{ghost_ent}`！"
                            "在电子评标中出现无关项目名称属典型复制串标铁证，必须彻底清除并替换为本项目真实信息。"
                        ),
                    })

            # 2) 《实施条例》第40条高危“同错现象”词典检查
            for err_pat, sev, err_msg in SHARED_ERROR_PATTERNS:
                if err_pat.search(line_txt):
                    target_bucket = blocking_issues if sev == "error" else warnings
                    target_bucket.append({
                        "file": rel_name,
                        "line": ln,
                        "severity": sev,
                        "message": f"{err_msg}（原文：`{line_txt.strip()[:65]}`）",
                    })

            # 3) AIGC 高同质化八股骨架嗅探（若该行无任何量化参数且无本项目锚点）
            for f_pat, f_desc in AIGC_FORMULAIC_PATTERNS:
                if f_pat.search(line_txt):
                    has_anchor = any(a in line_txt for a in curr_entities)
                    has_num = bool(re.search(r"\d+(?:\.\d+)?\s*(?:%|MPa|mm|cm|m|℃|d)", line_txt))
                    if not has_anchor and not has_num:
                        cold_start_boilerplate_hits += 1
                        warnings.append({
                            "file": rel_name,
                            "line": ln,
                            "severity": "warning",
                            "message": f"[AIGC同质化八股预警] {f_desc}：`{line_txt.strip()[:65]}`，请绑定本项目具体部位与定量指标改写",
                        })

        line_entries = strip_public_corpus_keep_lines(raw, dynamic_phrases=dyn_phrases)
        clean_joined = "".join(seg for _, seg in line_entries)
        fps = winnowing_5gram_fingerprints(clean_joined)
        all_curr_fps.update(fps)

        skel = build_syntactic_skeleton_counter(raw, project_entities=list(curr_entities))
        global_curr_skeleton.update(skel)
        sents = extract_long_sentences(raw, dynamic_phrases=dyn_phrases)

        # 4) 冷启动内置“公网烂大街母本长句”碰撞检测
        for s in sents:
            for pub_zh in builtin_boilerplate_zh:
                sim = sentence_dice_similarity(s["zh"], pub_zh)
                if sim >= 0.76:
                    cold_start_boilerplate_hits += 1
                    warnings.append({
                        "file": rel_name,
                        "line": s["line"],
                        "severity": "warning",
                        "message": (
                            f"[公网通用母本雷同预警] 与常见公开施组范本套话高度雷同（相似度 {round(sim * 100, 1)}%）：`{s['raw'][:65]}`"
                        ),
                    })
                    break

        curr_chapters.append({
            "file": rel_name,
            "title": ch_title,
            "category": category,
            "line_entries": line_entries,
            "fps": fps,
            "skeleton_vec": skel,
            "sentences": sents,
        })

    if cold_start_boilerplate_hits >= 4:
        blocking_issues.append({
            "file": "<cold_start_homogenization>",
            "severity": "error",
            "message": (
                f"[青天反同质化红线] 全文检出 {cold_start_boilerplate_hits} 处公网通用母本套话或 AIGC 八股模板句（上限允许 3 处）！"
                "即便无历史标书比对，此类通用段落也会在同标段横向语义查重中撞车，请结合本项目清单量、工期月份与现场条件彻底重写。"
            ),
        })

    # 第二遍：同标书内跨章节自我复制粘贴检测（拦截并发 author 子代理写出重复段落）
    for i in range(len(curr_chapters)):
        for j in range(i + 1, len(curr_chapters)):
            ch_a, ch_b = curr_chapters[i], curr_chapters[j]
            for sa in ch_a["sentences"]:
                for sb in ch_b["sentences"]:
                    sim = sentence_dice_similarity(sa["zh"], sb["zh"])
                    if sim >= 0.86:
                        intra_doc_dup_sentences += 1
                        warnings.append({
                            "file": ch_b["file"],
                            "line": sb["line"],
                            "severity": "warning",
                            "message": (
                                f"[跨章内部重复] 与 `{ch_a['file']}` L{sa['line']} 存在高度雷同长句（{round(sim * 100, 1)}%）：`{sb['raw'][:60]}`"
                            ),
                        })
                        break
    if intra_doc_dup_sentences >= 4:
        blocking_issues.append({
            "file": "<intra_document_duplication>",
            "severity": "error",
            "message": f"[青天版面与查重红线] 本标书内部不同章节间检出 {intra_doc_dup_sentences} 处整句自我复制粘贴，请按各章职责去重精炼！",
        })

    # 第三遍：与本地历史标书库（`other_projects`）做跨项目文本 + 骨架 + 滑窗 + 长句 + 图表 dHash 深度碰撞
    max_global_containment = 0.0
    max_global_skeleton_cosine = 0.0
    worst_matched_project = ""
    total_cross_dup_sentences = 0
    chapter_reports: list[dict[str, Any]] = []

    hist_parsed: list[dict[str, Any]] = []
    for h_key, h_proj in other_projects.items():
        h_global_fps = {int(x, 16) for x in (h_proj.get("global_fingerprints") or [])}
        h_ch_list = []
        for hc in h_proj.get("chapters") or []:
            h_ch_list.append({
                "file": hc.get("file", ""),
                "title": hc.get("title", ""),
                "fps": {int(x, 16) for x in (hc.get("fingerprints") or [])},
                "skeleton_vec": hc.get("skeleton_vec") or {},
                "sentences": hc.get("sentences") or [],
            })
        hist_parsed.append({
            "key": h_key,
            "name": str(h_proj.get("project_name") or h_key),
            "global_fps": h_global_fps,
            "global_skeleton_vec": h_proj.get("global_skeleton_vec") or {},
            "chapters": h_ch_list,
            "images": h_proj.get("images") or [],
        })

        if all_curr_fps and h_global_fps:
            g_cont = round(len(all_curr_fps & h_global_fps) / max(1, len(all_curr_fps)), 4)
            if g_cont > max_global_containment:
                max_global_containment = g_cont
                worst_matched_project = str(h_proj.get("project_name") or h_key)
        g_cos = cosine_counter_similarity(dict(global_curr_skeleton), h_proj.get("global_skeleton_vec") or {})
        if g_cos > max_global_skeleton_cosine:
            max_global_skeleton_cosine = g_cos
            if not worst_matched_project:
                worst_matched_project = str(h_proj.get("project_name") or h_key)

    for ch in curr_chapters:
        cat_cfg = CHAPTER_CATEGORY_THRESHOLDS[ch["category"]]
        ch_max_cont = 0.0
        ch_max_win_peak = 0.0
        ch_win_line = 1
        ch_win_preview = ""
        ch_max_skel = 0.0
        ch_matched_proj = ""
        ch_dup_hits: list[dict[str, Any]] = []

        for hp in hist_parsed:
            if ch["fps"] and hp["global_fps"]:
                cont = round(len(ch["fps"] & hp["global_fps"]) / len(ch["fps"]), 4)
                if cont > ch_max_cont:
                    ch_max_cont = cont
                    ch_matched_proj = hp["name"]

                w_peak, w_ln, w_prev = peak_window_containment(ch["line_entries"], hp["global_fps"])
                if w_peak > ch_max_win_peak:
                    ch_max_win_peak = w_peak
                    ch_win_line = w_ln
                    ch_win_preview = w_prev
                    ch_matched_proj = hp["name"]

            for hc in hp["chapters"]:
                scos = cosine_counter_similarity(ch["skeleton_vec"], hc["skeleton_vec"])
                if scos > ch_max_skel:
                    ch_max_skel = scos
                    if not ch_matched_proj:
                        ch_matched_proj = hp["name"]

            # 长句精确碰撞定位
            for cs in ch["sentences"]:
                if len(ch_dup_hits) >= 8:
                    break
                matched_here = False
                for hc in hp["chapters"]:
                    for hs in hc["sentences"]:
                        sim = sentence_dice_similarity(cs["zh"], hs.get("zh", ""))
                        if sim >= 0.82:
                            ch_dup_hits.append({
                                "line": cs["line"],
                                "similarity": sim,
                                "snippet": cs["raw"][:75],
                                "historical_project": hp["name"],
                                "historical_chapter": hc["title"],
                            })
                            matched_here = True
                            break
                    if matched_here:
                        break

        total_cross_dup_sentences += len(ch_dup_hits)

        if (
            ch_max_cont > cat_cfg["max_containment"]
            or ch_max_win_peak > cat_cfg["max_window_peak"]
            or ch_max_skel > cat_cfg["max_skeleton_cosine"]
            or len(ch_dup_hits) > int(cat_cfg["max_dup_sentences"])
        ):
            blocking_issues.append({
                "file": ch["file"],
                "line": ch_dup_hits[0]["line"] if ch_dup_hits else ch_win_line,
                "severity": "error",
                "message": (
                    f"[青天查重防雷同红线] `{ch['file']}`（{cat_cfg['label']}）与历史标书《{ch_matched_proj or worst_matched_project}》高度撞车："
                    f"全章指纹重合 {round(ch_max_cont * 100, 1)}%（上限 {round(cat_cfg['max_containment'] * 100)}%）、"
                    f"250字局部窗口峰值 {round(ch_max_win_peak * 100, 1)}%（L{ch_win_line}: `{ch_win_preview[:40]}...`）、"
                    f"去参数句法骨架余弦 {ch_max_skel}（上限 {cat_cfg['max_skeleton_cosine']}）、"
                    f"雷同长句 {len(ch_dup_hits)} 处。请紧扣本项目具体工况与参数彻底重构！"
                ),
            })

        chapter_reports.append({
            "file": ch["file"],
            "category": ch["category"],
            "max_containment": ch_max_cont,
            "max_window_peak": ch_max_win_peak,
            "window_peak_line": ch_win_line,
            "max_skeleton_cosine": ch_max_skel,
            "duplicate_sentence_count": len(ch_dup_hits),
            "duplicate_samples": ch_dup_hits[:4],
        })

    if (
        max_global_containment > GLOBAL_RADAR_THRESHOLDS["max_global_containment"]
        or max_global_skeleton_cosine > GLOBAL_RADAR_THRESHOLDS["max_global_skeleton_cosine"]
        or total_cross_dup_sentences > GLOBAL_RADAR_THRESHOLDS["max_total_dup_sentences"]
    ):
        blocking_issues.append({
            "file": "<global_similarity_radar>",
            "severity": "error",
            "message": (
                f"[青天全局查重红线] 本标书与历史项目《{worst_matched_project}》全文技术叙述重合度 {round(max_global_containment * 100, 1)}%"
                f"（句法骨架相似度 {max_global_skeleton_cosine}，跨项目雷同长句合计 {total_cross_dup_sentences} 处），超出安全阈值！"
            ),
        })

    # 第四遍：配图 64-bit dHash 跨项目视觉雷同检测
    image_collisions: list[dict[str, Any]] = []
    if workspace_dir is not None and (workspace_dir / "assets").is_dir() and hist_parsed:
        for png in sorted((workspace_dir / "assets").glob("*.png")):
            if png.name.startswith("_"):
                continue
            try:
                curr_dhash = compute_image_dhash_64(png)
            except Exception:
                continue
            for hp in hist_parsed:
                for himg in hp["images"]:
                    dist = hamming_distance_hex64(curr_dhash, str(himg.get("dhash") or ""))
                    if dist <= GLOBAL_RADAR_THRESHOLDS["max_image_dhash_hamming"]:
                        image_collisions.append({
                            "asset": f"assets/{png.name}",
                            "hamming_distance": dist,
                            "historical_project": hp["name"],
                            "historical_image": himg.get("name"),
                        })
                        warnings.append({
                            "file": f"assets/{png.name}",
                            "severity": "warning",
                            "message": (
                                f"[青天图表视觉查重预警] `assets/{png.name}` 与历史项目《{hp['name']}》配图 `{himg.get('name')}` "
                                f"视觉感知哈希海明距离仅为 {dist}（≤6 属构图高度相似），建议切换 `layout_variant` 布局变体。"
                            ),
                        })

    return {
        "passed_similarity": len(blocking_issues) == 0,
        "cold_start_mode": cold_start_mode,
        "vault_dir": str(target_vault),
        "project_key": current_pkey,
        "style_variant_seed": identity["style_variant_seed"],
        "vault_compared_projects": len(other_projects),
        "max_global_containment": max_global_containment,
        "max_global_skeleton_cosine": max_global_skeleton_cosine,
        "total_cross_dup_sentences": total_cross_dup_sentences,
        "cold_start_boilerplate_hits": cold_start_boilerplate_hits,
        "intra_doc_dup_sentences": intra_doc_dup_sentences,
        "image_collisions": image_collisions,
        "blocking_issues": blocking_issues,
        "warnings": warnings[:30],
        "chapter_reports": chapter_reports,
    }

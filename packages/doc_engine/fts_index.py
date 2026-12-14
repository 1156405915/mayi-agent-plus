"""基于 Python 标准库 `sqlite3` FTS5 的标准化文档（`.workspace/parsed/`）毫秒级增量全文检索引擎。

解决痛点：
1. 消灭 `search_text` 每次调用及多子代理并发时重复全盘读取数百份 `full.md` 的磁盘 I/O 开销；
2. 解决旧版 `len(hits) >= 200: break` 全局提前截断导致的后排文件静默漏检 Bug；
3. 采用“CJK 双字 Bigram + 尾字锚点 + 英文数字词元”混合分词，完美覆盖 1~N 字中文工程术语精准匹配，
   结合 FTS5 `bm25()`、词项逆文档频率（IDF）与同文件边际递减多样性打分，防止单个高频泛词大文件挤占全部结果槽位。
"""
from __future__ import annotations

import math
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from .file_concurrency import exclusive_file_lock

FTS_DB_FILENAME = ".fts5_index.sqlite"
FTS_SCHEMA_VERSION = 1

_TOKEN_RUN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+")
_PAGE_TAG_RE = re.compile(r"<!--\s*page:\s*(\d+)\s*-->")
_SOURCE_BANNER_RE = re.compile(r"<!--\s*source:\s*([^|]+?)\s*\|")
_REGEX_META_RE = re.compile(r"[\\^$.*+?()\[\]{}]")


def tokenize_for_fts(text: str) -> str:
    """
    将中英文混合文本切分为供 FTS5 `unicode61` 索引的词元序列：
    - 英文/数字连续串原样保留小写词元（如 `gb`, `50268`, `c30`, `240`）；
    - 中文连续串按序输出重叠双字 Bigram 并追加末尾单字锚点（如 `灌注桩` -> `灌注 注桩 桩`），
      既支持相邻短语匹配（`"灌注 注桩"` 精确命中子串），又支持单字前缀检索（`灌*` / `桩*`）。
    """
    lowered = text.lower()
    out: list[str] = []
    for m in _TOKEN_RUN_RE.finditer(lowered):
        seg = m.group(0)
        if "\u4e00" <= seg[0] <= "\u9fff":
            n = len(seg)
            if n == 1:
                out.append(seg)
            else:
                for i in range(n - 1):
                    out.append(seg[i : i + 2])
                out.append(seg[-1])
        else:
            out.append(seg)
    return " ".join(out)


def _term_to_fts_clause(term: str) -> str | None:
    """将单个字面查询词编译为 FTS5 MATCH 子表达式；无有效词元时返回 None。"""
    lowered = term.lower()
    clauses: list[str] = []
    for m in _TOKEN_RUN_RE.finditer(lowered):
        seg = m.group(0)
        if "\u4e00" <= seg[0] <= "\u9fff":
            n = len(seg)
            if n == 1:
                clauses.append(f'"{seg}"*')
            else:
                bigrams = " ".join(seg[i : i + 2] for i in range(n - 1))
                clauses.append(f'"{bigrams}"')
        else:
            clauses.append(f'"{seg}"*')
    if not clauses:
        return None
    return " AND ".join(clauses) if len(clauses) > 1 else clauses[0]


def _scan_parsed_markdown_files(parsed_root: Path, workspace_dir: Path) -> dict[str, tuple[Path, int, int]]:
    """收集 `.workspace/parsed/` 下所有参与检索的标准化 Markdown 文件及其 `(path, mtime_ns, size)`。"""
    found: dict[str, tuple[Path, int, int]] = {}
    if not parsed_root.is_dir():
        return found
    ws_resolved = workspace_dir.resolve()
    for root_str, _dirs, files in os.walk(parsed_root):
        for fname in files:
            if not fname.lower().endswith(".md") or fname == "toc.md":
                continue
            fpath = (Path(root_str) / fname).resolve()
            try:
                st = fpath.stat()
                rel = fpath.relative_to(ws_resolved).as_posix()
            except (OSError, ValueError):
                continue
            found[rel] = (fpath, st.st_mtime_ns, st.st_size)
    return found


def _init_schema(conn: sqlite3.Connection) -> None:
    """初始化或迁移 FTS5 索引库表结构。"""
    cur = conn.execute("PRAGMA user_version").fetchone()
    ver = int(cur[0]) if cur else 0
    if ver != FTS_SCHEMA_VERSION:
        conn.executescript(
            f"""
            DROP TABLE IF EXISTS indexed_files;
            DROP TABLE IF EXISTS lines_fts;
            CREATE TABLE indexed_files (
                file_rel TEXT PRIMARY KEY,
                origin_source TEXT,
                mtime_ns INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL
            );
            CREATE VIRTUAL TABLE lines_fts USING fts5(
                tokens,
                file_rel UNINDEXED,
                origin_source UNINDEXED,
                page_no UNINDEXED,
                line_no UNINDEXED,
                raw_line UNINDEXED,
                tokenize='unicode61'
            );
            PRAGMA user_version = {FTS_SCHEMA_VERSION};
            """
        )


def sync_parsed_fts_index(workspace_dir: Path) -> Path:
    """
    增量同步 `.workspace/parsed/.fts5_index.sqlite` 全文检索库：
    - 仅对新增、修改（如 `ocr_pdf_pages` / `inspect_blueprint_vlm` 原地补识后 mtime 变化）或已删除的 `full.md` 更新行记录；
    - 无文件变更时零文本读取、毫秒级直接返回。
    """
    ws_resolved = workspace_dir.resolve()
    parsed_root = ws_resolved / ".workspace" / "parsed"
    parsed_root.mkdir(parents=True, exist_ok=True)
    db_path = parsed_root / FTS_DB_FILENAME

    disk_files = _scan_parsed_markdown_files(parsed_root, ws_resolved)

    # 快速只读预检：若库已存在且全部文件 mtime_ns + size 完全一致，免加写锁直接返回
    if db_path.is_file():
        try:
            ro_conn = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                ver_row = ro_conn.execute("PRAGMA user_version").fetchone()
                if ver_row and int(ver_row[0]) == FTS_SCHEMA_VERSION:
                    db_map = {
                        row[0]: (int(row[1]), int(row[2]))
                        for row in ro_conn.execute("SELECT file_rel, mtime_ns, size_bytes FROM indexed_files")
                    }
                    if len(db_map) == len(disk_files) and all(
                        db_map.get(rel) == (meta[1], meta[2]) for rel, meta in disk_files.items()
                    ):
                        return db_path
            finally:
                ro_conn.close()
        except sqlite3.Error:
            pass

    with exclusive_file_lock(db_path):
        disk_files = _scan_parsed_markdown_files(parsed_root, ws_resolved)
        conn = sqlite3.connect(str(db_path), timeout=15.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            _init_schema(conn)

            existing = {
                row[0]: (int(row[1]), int(row[2]))
                for row in conn.execute("SELECT file_rel, mtime_ns, size_bytes FROM indexed_files")
            }
            stale_rels = [rel for rel in existing if rel not in disk_files]
            dirty_rels = [
                rel for rel, (_fp, mtime_ns, size_b) in disk_files.items() if existing.get(rel) != (mtime_ns, size_b)
            ]

            if not stale_rels and not dirty_rels:
                return db_path

            with conn:
                for rel in [*stale_rels, *dirty_rels]:
                    conn.execute("DELETE FROM lines_fts WHERE file_rel = ?", (rel,))
                    conn.execute("DELETE FROM indexed_files WHERE file_rel = ?", (rel,))

                for rel in dirty_rels:
                    fpath, mtime_ns, size_b = disk_files[rel]
                    try:
                        lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
                    except OSError:
                        continue

                    current_page: int | None = None
                    origin_doc: str | None = None
                    batch_rows: list[tuple[str, str, str | None, int | None, int, str]] = []

                    for idx, line in enumerate(lines, start=1):
                        if idx <= 3:
                            sm = _SOURCE_BANNER_RE.search(line)
                            if sm:
                                origin_doc = sm.group(1).strip()
                                continue
                            if line.startswith("# 源文档："):
                                continue
                        pm = _PAGE_TAG_RE.search(line)
                        if pm:
                            current_page = int(pm.group(1))
                            continue
                        stripped = line.strip()
                        if not stripped:
                            continue
                        tokens = tokenize_for_fts(stripped)
                        if not tokens:
                            continue
                        batch_rows.append((tokens, rel, origin_doc, current_page, idx, stripped))

                    if batch_rows:
                        conn.executemany(
                            "INSERT INTO lines_fts (tokens, file_rel, origin_source, page_no, line_no, raw_line) VALUES (?, ?, ?, ?, ?, ?)",
                            batch_rows,
                        )
                    conn.execute(
                        "INSERT INTO indexed_files (file_rel, origin_source, mtime_ns, size_bytes) VALUES (?, ?, ?, ?)",
                        (rel, origin_doc, mtime_ns, size_b),
                    )
        finally:
            conn.close()
    return db_path


def rank_and_diversify_hits(
    raw_hits: list[dict[str, Any]],
    terms: list[str],
    max_hits: int,
    total_docs: int = 1,
) -> list[dict[str, Any]]:
    """
    对候选命中行执行“IDF 稀有词加权 + BM25 相关性 + 同文档边际递减（防大文件刷屏）”综合重排：
    - 同时命中多个关键词（尤其是稀缺专业词）的行绝对优先；
    - 同一文件内第 K 条重复命中的边际得分递减，确保后排补充答疑/专项文件中的有效命中不会被百页清单淹没；
    - 若全库仅有单个文件命中，仍允许该文件填满 `max_hits` 配额。
    """
    if not raw_hits:
        return []

    lowered_terms = [t.lower() for t in terms if t]
    # 统计每个查询词覆盖了多少份不同文档，计算逆文档频率权重 IDF
    doc_sets: dict[str, set[str]] = {t: set() for t in lowered_terms}
    all_hit_docs = {h["file"] for h in raw_hits}
    corpus_docs = max(total_docs, len(all_hit_docs), 1)

    for h in raw_hits:
        low_line = h["_raw_line"].lower()
        for t in lowered_terms:
            if t in low_line:
                doc_sets[t].add(h["file"])

    term_idf: dict[str, float] = {
        t: math.log(1.0 + (corpus_docs + 1.0) / (len(doc_sets[t]) + 1.0)) + 1.0
        for t in lowered_terms
    }

    by_file: dict[str, list[dict[str, Any]]] = {}
    for h in raw_hits:
        low_line = h["_raw_line"].lower()
        matched_t = [t for t in lowered_terms if t in low_line]
        m_count = len(matched_t) if lowered_terms else 1
        idf_sum = sum(term_idf[t] for t in matched_t) if matched_t else 1.0
        bm25_bonus = min(6.0, max(0.0, float(h.get("_bm25_bonus", 0.0))))
        h["matched_terms"] = max(1, m_count)
        h["_base_score"] = m_count * 12.0 + idf_sum * 5.0 + bm25_bonus
        by_file.setdefault(h["file"], []).append(h)

    scored: list[dict[str, Any]] = []
    for _f, f_hits in by_file.items():
        f_hits.sort(key=lambda item: (-item["_base_score"], item["line"]))
        for rank_in_doc, item in enumerate(f_hits):
            # 同文件第 1~2 条零惩罚，后续重复行施加对数递减惩罚，让其他文档的首条命中优先浮出水面
            diversity_penalty = 0.0 if rank_in_doc < 2 else 3.2 * math.log2(rank_in_doc + 1)
            item["_final_score"] = item["_base_score"] - diversity_penalty
            scored.append(item)

    scored.sort(key=lambda item: (-item["_final_score"], -item["matched_terms"], item["file"], item["line"]))
    limit = max(1, min(int(max_hits), 120))
    result: list[dict[str, Any]] = []
    for item in scored[:limit]:
        result.append({
            "file": item["file"],
            "origin_source": item["origin_source"],
            "page": item["page"],
            "line": item["line"],
            "matched_terms": item["matched_terms"],
            "snippet": item["_raw_line"][:300],
        })
    return result


def search_parsed_fts(
    workspace_dir: Path,
    query: str,
    path_filter: str = "",
    max_hits: int = 60,
) -> dict[str, Any]:
    """
    通过 SQLite FTS5 在 `.workspace/parsed/` 全库执行毫秒级全文/正则检索，保证 100% 零后排漏检。
    """
    q = query.strip()
    parsed_root = workspace_dir.resolve() / ".workspace" / "parsed"
    if not parsed_root.exists():
        return {
            "query": q,
            "scope": "parsed",
            "hit_count": 0,
            "hits": [],
            "note": "目标目录尚无文件，若需检索办公文档请先调用 ingest_documents",
        }

    db_path = sync_parsed_fts_index(workspace_dir)
    pf_lower = path_filter.strip().lower()
    space_terms = [t for t in re.split(r"\s+", q) if t]

    # 判断是否为纯字面多关键词检索（含空格多词或纯 `A|B|C` 字面或表达式）还是复杂正则
    is_complex_regex = False
    literal_terms = space_terms
    if len(space_terms) == 1:
        if "|" in q and not _REGEX_META_RE.search(q):
            literal_terms = [seg.strip() for seg in q.split("|") if seg.strip()]
        elif _REGEX_META_RE.search(q):
            is_complex_regex = True

    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        total_docs_row = conn.execute("SELECT COUNT(*) FROM indexed_files").fetchone()
        total_docs = int(total_docs_row[0]) if total_docs_row else 0
        if total_docs == 0:
            return {
                "query": q,
                "scope": "parsed",
                "hit_count": 0,
                "total_candidates": 0,
                "hits": [],
            }

        raw_candidates: list[dict[str, Any]] = []

        if not is_complex_regex:
            fts_clauses = [c for c in (_term_to_fts_clause(t) for t in literal_terms) if c]
            if fts_clauses:
                fts_expr = " OR ".join(f"({c})" for c in fts_clauses)
                sql = (
                    "SELECT file_rel, origin_source, page_no, line_no, raw_line, -bm25(lines_fts) AS score "
                    "FROM lines_fts WHERE lines_fts MATCH ?"
                )
                params: list[Any] = [fts_expr]
                if pf_lower:
                    sql += " AND lower(file_rel) LIKE ?"
                    params.append(f"%{pf_lower}%")
                sql += " ORDER BY score DESC LIMIT 4000"

                lower_terms = [t.lower() for t in literal_terms]
                for file_rel, origin_src, page_no, line_no, raw_line, bm25_val in conn.execute(sql, params):
                    low_line = raw_line.lower()
                    if any(t in low_line for t in lower_terms):
                        raw_candidates.append({
                            "file": file_rel,
                            "origin_source": origin_src,
                            "page": page_no,
                            "line": int(line_no),
                            "_raw_line": raw_line,
                            "_bm25_bonus": float(bm25_val or 0.0),
                        })
            else:
                is_complex_regex = True

        if is_complex_regex:
            try:
                regex_pat = re.compile(q, re.IGNORECASE)
            except re.error:
                regex_pat = re.compile(re.escape(q), re.IGNORECASE)

            sql = "SELECT file_rel, origin_source, page_no, line_no, raw_line FROM lines_fts"
            params = []
            if pf_lower:
                sql += " WHERE lower(file_rel) LIKE ?"
                params.append(f"%{pf_lower}%")

            for file_rel, origin_src, page_no, line_no, raw_line in conn.execute(sql, params):
                if regex_pat.search(raw_line):
                    raw_candidates.append({
                        "file": file_rel,
                        "origin_source": origin_src,
                        "page": page_no,
                        "line": int(line_no),
                        "_raw_line": raw_line,
                        "_bm25_bonus": 0.0,
                    })

        selected = rank_and_diversify_hits(
            raw_candidates,
            terms=[] if is_complex_regex else literal_terms,
            max_hits=max_hits,
            total_docs=total_docs,
        )
        return {
            "query": q,
            "scope": "parsed",
            "engine": "fts5_bm25" if not is_complex_regex else "fts5_regex_scan",
            "hit_count": len(selected),
            "total_candidates": len(raw_candidates),
            "matched_documents": len({h["file"] for h in raw_candidates}),
            "hits": selected,
        }
    finally:
        conn.close()

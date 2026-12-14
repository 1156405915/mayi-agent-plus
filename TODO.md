# 待办事项清单（TODO）

> **P0 核心高分与防废标技术护城河已全部落地闭环！** 剩余体验打磨与商业分发储备见：[docs/roadmap-todo.md](docs/roadmap-todo.md)

## 中期架构与并发/检索/记忆/解耦加固（M12~M15 已全部落地验收）

- [x] **ARCH-1** Python 薄内核常驻守护进程化与多会话 NDJSON-RPC 多路复用（已完成阶段一流式双层节流与记忆源统一、阶段二 `runtime/daemon.py` 多路复用常驻内核、阶段三 `DaemonSupervisor` 自愈监管与默认切换，支持 `MAYI_RUNTIME_MODE=oneshot` 一键回退）——架构与验收说明见：[docs/engine/persistent-python-daemon-plan.md](docs/engine/persistent-python-daemon-plan.md)
- [x] **ARCH-2** 中危架构缺陷三连清零：`full.md` 跨线程/跨进程文件锁页槽无损合并 + `bid-vault/projects/*.json` 一项目一文件无锁分片归档、`sqlite3` FTS5 增量倒排索引与 BM25/IDF 跨文档均衡检索（零后排漏检）、历史超大 `tool_use.input` 递归折叠与已完成回合 `ThinkingBlock` 自动剥离
- [x] **ARCH-3** 通用薄内核 100% 行业解耦（建筑/招投标角色提示词与青天雷达挂载下沉至 `skills/document-authoring/skill_profile.json`）+ 便携式 Python 净化瘦身（清除全部闲置无签名附属 `.exe` 与 40MB OpenCV 视频编解码冗余库）

## P1 / P2：次优先级体验打磨与商业分发储备（按需推进）

- [ ] **P1-1** 客户端专属高清 `.ico` 应用图标替换与工作台右栏轻量化重构（精简后期不再需要的右侧 MD 实时预览区，突出进度与交付成果卡）
- [ ] **P2-1** 云服务器轻量激活码与 API Key 额度代理网关（面向多同事/外部客户分发）

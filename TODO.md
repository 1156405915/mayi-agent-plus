# 待办事项清单（TODO）

> **P0 核心高分与防废标技术护城河已全部落地闭环！** 剩余体验打磨与商业分发储备见：[docs/roadmap-todo.md](docs/roadmap-todo.md)

## 中期架构性能优化（M13 已完成三阶段平滑迁移闭环）

- [x] **ARCH-1** Python 薄内核常驻守护进程化与多会话 NDJSON-RPC 多路复用（已完成阶段一流式双层节流与记忆源统一、阶段二 `runtime/daemon.py` 多路复用常驻内核、阶段三 `DaemonSupervisor` 自愈监管与默认切换，支持 `MAYI_RUNTIME_MODE=oneshot` 一键回退）——架构与验收说明见：[docs/engine/persistent-python-daemon-plan.md](docs/engine/persistent-python-daemon-plan.md)

## P1 / P2：次优先级体验打磨与商业分发储备（按需推进）

- [ ] **P1-1** 右栏原生支持 `.png` 配图缩放预览与“青天五维评标得分雷达卡”可视化展示
- [ ] **P1-2** 客户端专属高清 `.ico` 应用图标替换与安装包无损瘦身（裁剪多语言包与闲置子依赖）
- [ ] **P2-1** 云服务器轻量激活码与 API Key 额度代理网关（面向多同事/外部客户分发）

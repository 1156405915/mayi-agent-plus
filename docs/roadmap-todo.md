# 蚂蚁 Agent Plus 待办演进路线图（未完成事项）

> **说明**：青天大模型“AI 类人双层评分 + 六维防雷同查重与冷启动反同质化雷达 + 暗标 OOXML/PNG 零痕迹净化 + Word COM 防弹窗强杀测页”已完成开发落地（详见专篇设计文档 [docs/skills/04-qingtian-v2-scoring-and-radar.md](skills/04-qingtian-v2-scoring-and-radar.md)）。本文仅保留后续待实施事项。

---

## 一、剩余待办优先级总览

| 优先级 | 编号 | 待办模块 | 核心目标与评标提分价值 | 状态 |
|---|---|---|---|---|
| **P0（最高）** | **P0-1** | **多模型分工路由（`reasoner` 严审 + `flash` 快写 + `Qwen2.5-VL` 识图）** | 文本端同账号高低搭配降本提质，识图端独立接入多模态视觉大模型专攻扫描件与施工蓝图 | 📋 待实施 |
| **P0（最高）** | **P0-2** | **多模态视觉大模型（VLM）主力识图：专攻扫描件与 CAD 施工蓝图** | 原生电子文档走本地秒读，盖章扫描件与 `@A3.pdf` 施工蓝图由 `Qwen2.5-VL` 提取结构层尺寸并与清单交叉校核 | 📋 待实施 |
| **P0（最高）** | **P0-3** | **纯本地矢量制图双轨制扩展（`labor_curve` + `vector_canvas.py`）** | 禁用文生图模型防汉字乱码与暗标废标；新增劳动力包络图参数引擎与定制构造断面矢量绘图组件库 | 📋 待实施 |
| **P1（中）** | P1-1 | 右栏 `.png` 原生预览与青天五维雷达得分可视化卡 | 在工作台右栏直观展示配图大图与青天五维得分条、整改销项记录 | ⏳ 低优储备 |
| **P1（中）** | P1-2 | 客户端专属品牌 `.ico` 图标与安装包无损瘦身 | 替换默认 Electron 图标，剔除闲置子依赖与多国语言包（327MB → ~250MB） | ⏳ 低优储备 |
| **P2（低）** | P2-1 | 服务端轻量激活码与 API Key 额度转发网关 | 面向多同事/外部客户分发时隐藏主 API Key 并按账号控制调用额度 | ⏳ 远期储备 |

---

## 二、未完成 P0 模块详细技术实施方案

### P0-1：同账号双模型高低混搭路由与 `deepseek-reasoner` 深度适配

1. **协议与前端配置层**（`src/shared/protocol.ts`、`src/main/store.ts`、`SettingsModal.vue`）：
   - `AppSettings` 新增可选字段：`reasoningModel?: string`（默认推荐填 `deepseek-reasoner`，留空时回退使用 `model`）以及 `visionModel?: string`、`visionBaseUrl?: string`、`visionApiKey?: string`。
2. **`deepseek-reasoner` 多轮工具调用协议关键适配**：
   - 在 `runtime/model_factory.py` 的 `build_generation_kwargs()` 中识别含 `reasoner` 或 `-r1` 的模型名：不注入 `extra_body={"thinking": {"type": "disabled"}}`，并赋予 `max_tokens=32768`；
   - 实现 `ReasoningAwareOpenAIFormatter(OpenAIChatFormatter)`：组装含 `tool_calls` 的 `assistant` 消息时原样回传 `reasoning_content` 字段，防止 HTTP 400 报错。
3. **子代理池按角色自动切换模型**（`runtime/orchestrator.py` & `runtime/tools_subagent.py`）：
   - 当 `role in ("inspector", "reviewer")` 时挂载深度推理模型，其余并发提取与写稿角色挂载高速模型。

---

### P0-2：识图端接入多模态视觉大模型（如 `Qwen2.5-VL`），攻克扫描件与 CAD 施工蓝图

1. **智能分层分流**：
   - 原生电子版 PDF / Word / Excel（约占 80%）继续走本地 `doc_engine` 秒级直读；
   - 盖章扫描补疑文件与 `@A3.pdf` CAD 施工蓝图路由给 `visionModel` 深度解析（本地 RapidOCR 作断网保底）。
2. **新增内核工具 `inspect_blueprint_vlm`**（`packages/doc_engine/blueprint_reader.py` + `runtime/tools_ingest.py`）：
   - 用 `pypdfium2` 渲染 `2048~2560px` 高清图，提取图签、道路各结构层厚度与材料配比、边坡及管基包角尺寸，并与 Excel 清单特征做自动交叉比对防读数幻觉；支持 `crop_region` 裁剪节点大样存入 `assets/`。

---

### P0-3：画图端纯本地精准矢量双轨制扩展

1. **轨道一扩展（`render_charts.py`）**：
   - 新增 `labor_curve`（劳动力动态投入堆叠柱状-峰值包络折线图与均衡系数 `K`）。
2. **轨道二新增（`packages/doc_engine/vector_canvas.py`）**：
   - 提供 300 DPI 超采样画布、原生宋体/黑体加载器、明标/暗标锁死调色板（`--blind` 下强制 `#FFFFFF`/`#000000` 斜线填充且严禁使用 `★/◆` 等特殊暗号符号）、尺寸双箭头线 `draw_dim_line`、剖面填充 `draw_hatch_rect` 以及文字包围盒几何碰撞越界自检器。
   - 配套沉淀 `skills/document-authoring/references/domain-checklists.md`（市政 / 房建 / 改造分专业现行有效国行地标与产能验算模板）。

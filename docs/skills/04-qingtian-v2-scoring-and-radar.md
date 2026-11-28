# 04 - 青天大模型 V2：AI 类人双层评分、六维防雷同雷达与暗标零痕迹体系

> 本文记录针对**合肥公共资源交易“青天大模型”（合公信〔2025〕82号及2026修订版）**与**国家发改委等八部门《发改法规〔2026〕195号》**完成的系统性架构升级。核心解决“AI 类人评审高分闭环”、“无历史标书冷启动与跨项目防雷同雷达监测”及“技术暗标零痕迹防废标”三大核心命题。

---

## 1. 法规与电子评标技术依据

1. **《中华人民共和国招标投标法实施条例》第四十条第（四）项**：不同投标人的投标文件异常一致的，视为相互串通投标（实务重点锁定“同错现象”、幽灵项目名残留、非公共语料段落与图表高度一致、底层软件属性同源）。
2. **《关于加快招标投标领域人工智能推广应用的实施意见》（发改法规〔2026〕195号）**：全面推行 AI 类人辅助评标与围串标智能监测，防范 AIGC 生成标书“千标一面”同质化风险。
3. **《合肥公共资源交易大模型开发建设与应用管理暂行办法》（合公信〔2025〕82号及2026修订）**：构建“AI 先行结构化细分采分点评审 + 专家依法复核（含综合评估法与评定分离）”及“技术标暗标 + 雷达监测”双轨机制。
4. **现行工程建设强制性规范体系**：全文强制通用规范 `GB 55001~55038`、`JGJ/T 46-2024`（替代已废止的 `JGJ 46-2005`）、住建部令第37号、建办质〔2018〕31号。

---

## 2. 全景质检与雷达门禁架构

```mermaid
flowchart TB
    BASE["00-facts.md + 01-requirements.md\n提取 project_key / 法定评分点 R-01..Rn / 总工期上限"]
    DRAFT["drafts/*.md + assets/*.png\n(render_charts 按项目种子自动派生拓扑变体)"]

    R1["五维质量与数理勾稽雷达 (qingtian_auditor.py)\n1. 废止标准黑名单拦截 (如 JGJ 46-2005)\n2. 跨章节工期越界与产能赤字核算\n3. 散文墙 / 模糊词 / 标题链 / 暗标彩图硬检"]
    R2["六维防雷同与冷启动雷达 (similarity_radar.py)\n1. 动态剥离国标全称与本项目招标原话白名单\n2. 冷启动: 公网套话母本 + AIGC八股 + 跨章自抄袭 + 同错词典\n3. 跨项目: 5-gram滑窗峰值 + 去参数句法骨架 + 幽灵路名 + 图表dHash"]
    INSP["独立 AI 类人评标官 (role=inspector)\n逐项核销 R-01..Rn + 五维打分 + 评定分离优缺点评语"]
    CERT["木桶校准与全要素 SHA-256 签证锁\n单维>=75% 且 总分>=90 -> 锁死草稿+配图+基线+明暗标模式"]
    DOCX["无痕 Word 编译与取证复检 (compile_word.py)\n清空 core.xml/app.xml 署名 -> 35s防死锁真机测页 -> 自动归档 bid-vault"]

    BASE & DRAFT --> R1 & R2 --> INSP --> CERT --> DOCX
```

---

## 3. 核心引擎实现要点

### 3.1 AI 类人双层评分与木桶校准（`packages/doc_engine/qingtian_auditor.py`）
- **法定评分点核销 + 评定分离双覆盖**：从 `01-requirements.md` 自动提取 `R-01 ~ R-N` 评分项编码，要求 `03-qingtian-review.md` 末尾评分卡逐项核销（单项得分率 $<75\%$ 直接阻断），并输出 `qualitative_review`（核心亮点、潜在短板与 `separation_verdict`）。
- **分维度木桶校准**：对完整性（30）、针对性（25）、合规性（20）、可落地性（15）、规范性（10）逐维执行 $S_d = \min(S_{\text{AI},d}, 0.65 S_{\text{AI},d} + 0.35 S_{\text{radar},d})$，且任一单维得分率低于 $75\%$ 即拒签准入证。
- **废止标准黑名单与跨章勾稽**：内置 `JGJ 46-2005`、`GB 50202-2002`、`GB 50204-2002`、`GB 50300-2001`、`JGJ 120-99`、`建质〔2009〕87号` 等作废标准拦截映射；自动校验全文 `D_start—D_end` 与横道图节点不超总工期上限，拦截“日均施工强度 $>$ 合计机械产能”的算账赤字。
- **全要素 `bundle_sha256` 锁死**：同时对 `drafts/*.md`、`assets/*.png` 二进制流、`00-facts.md`、`01-requirements.md` 及 `blind_mode` 签名，杜绝拿证后换彩图或改模式绕检。

### 3.2 兼顾“0历史标书冷启动”的六维防雷同雷达（`packages/doc_engine/similarity_radar.py`）
- **双态自适应设计**：
  - **冷启动态（`bid-vault` 初始为空，无需预置任何已中标老标书即可生效）**：内置公网高频施组母本套话句库、AIGC“事前-事中-事后”空泛八股骨架嗅探、同标书跨章节整句自抄袭检测，以及《实施条例》第40条高危“同错词典”（如`混泥土`、`沥青混和料`、`管径 m³`、`终凝后碾压`）。
  - **历史演进态（每编译通过一标自动归档，亦支持 `--mode import-vault` 批量导入老标书/母本）**：
    1. **动态三级白名单剥离**：保留原始行号偏移，自动剥离现行标准全称与当前项目招标文件/清单特征原话，确保合法引用国标零误报；
    2. **字面 + 骨架双粒度查重**：5-gram Winnowing + **250字滑动窗口最大局部包含度 $C_{\max}$** + **去参数句法骨架余弦相似度 $\cos\theta$**（将路名、数值、标准号槽位化，精准抓获“换路名换数字套模板”），按 A类核心区（18%）/ C类质安体系区（22%）/ B类工艺区（25%）分级设卡；
    3. **跨项目幽灵实体零容忍猎杀**：历史项目专属路名、交口名、项目编号一旦在新标书中残留 1 处即触发致命阻断；
    4. **配图 64-bit dHash 查重**：比对跨项目配图感知哈希海明距离（$d_H \le 6$ 预警），联动 `render_charts.py` 按 `project_key` 自动切换 3 套合规工程拓扑变体。

### 3.3 技术暗标零痕迹净化与防死锁测页（`docx_builder.py` / `docx_auditor.py` / `render_charts.py`）
- **OOXML 与 PNG 零痕迹净化**：导出 `.docx` 自动清空 `core.xml` 全部作者/修订人/备注并抹除 `app.xml` 中的 `python-docx` 特征码；所有配图清空 PNG `tEXt/iTXt` 块。
- **暗标全要素取证审计**：`audit_docx_file(blind_mode=True)` 逐张解包检查内嵌图片像素纯黑白性（$R=G=B$）、表格底纹 `w:shd`、批注修订残留、“我司/我公司”自称及 `★/◆/▲/※` 特殊暗号符号。
- **COM 测页进程树超时强杀**：`measure_real_page_count()` 采用 35s 超时 + `taskkill /F /T` 进程树强杀，彻底杜绝 Office/WPS 首次激活弹窗阻塞主流程。

### 3.4 多模型分工路由与 `deepseek-reasoner` 慢思考协议适配（`model_factory.py` / `tools_subagent.py`）
- **三路算力按认知难度分流**：
  - **高速并发通道（`model`）**：默认驱动主控日常调度、`researcher` 多源提炼与 `author` 6 章并发撰稿（自动注入 `thinking: disabled` 保极速）；
  - **深度质检通道（`reasoningModel`，推荐 `deepseek-reasoner`）**：复用同一套主账号凭证，在 `SubAgentPoolTool` 中对 `role in ("inspector", "reviewer")` 自动挂载慢思考推理模型（开放 32768 输出预算与 360s 思考窗口）；
  - **多模态识图通道（`visionModel`，默认 `qwen3-vl-plus`）**：在 `AppSettings` 与 `SettingsModal.vue` 中独立预置阿里云百炼兼容地址与 `qwen3-vl-plus` 槽位，专供后续扫描件与 CAD 蓝图精读。
- **`ReasoningAwareOpenAIFormatter` 协议保障**：解决 AgentScope 默认丢弃 `ThinkingBlock` 导致 `deepseek-reasoner` 多轮工具调用报 `HTTP 400 Missing reasoning_content` 的底层痛点——对当前用户回合内的全部 `assistant` 工具调用消息精准回传 `reasoning_content`（断点恢复缺失时兜底补 `""`），并自动剥离已完成历史回合的旧思考链。

### 3.5 `qwen3-vl-plus` 施工蓝图与盖章扫描件精读引擎（`blueprint_reader.py` / `tools_ingest.py`）
- **“80% 原生秒读 + 20% 蓝图/扫描件 VLM 精读”混合分流**：原生电子版文档继续由本地 `doc_engine` 零成本毫秒直读；`@A3.pdf` 施工蓝图与盖红章扫描补疑页通过 `inspect_blueprint_vlm` 渲染为长边 2400px 超清图交由 `qwen3-vl-plus` 解析图签、空间结构层厚与表格，并原地回写 `.workspace/parsed/*/full.md`（支持内容寻址哈希缓存，零重复计费；无视觉 Key 时无感回退本地 RapidOCR）。
- **工程量清单交叉防幻觉核验（`cross_verify_blueprint_against_boq`）**：自动将蓝图识读出的沥青型号、管径、混凝土标号与水稳水泥剂量同 Excel 清单交叉核对，拦截图纸细小字迹误读风险；同时支持归一化 `crop_region` 裁剪大样存入 `assets/`（技术暗标自动转为 `R=G=B` 纯灰阶无元数据 PNG）。

### 3.6 纯本地双轨矢量工程制图体系（`render_charts.py` + `vector_canvas.py` + `domain-checklists.md`）
- **轨道一（标准参数图扩展）**：`render_charts.py` 在横道图、组织树、工艺流基础上新增 `labor_curve`（多工种堆叠柱状 + 峰值包络线 + 均值虚线 + 劳动力均衡系数 $K = N_{\max}/\bar{N}$），暗标模式下自动切换 5 套纯黑白几何纹样区分工种。
- **轨道二（定制工程构造矢量底座 `VectorCanvas`）**：提供 2x 超采样抗锯齿画布、暗标物理色彩锁、工程材质剖面纹样（沥青/混凝土/碎石/砂垫层/素土/型钢/水体）、建筑斜杠尺寸线、引出标注与圆管包角断面，并在 `save(strict=True)` 内置**文字包围盒越界与压字碰撞几何自检器（`GeometryLayoutCollisionError`）**；配套 `domain-checklists.md` 沉淀市政/房建/改造三大专业现行有效规范与产能闭合算式模板。

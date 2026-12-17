# Label-Fast · 数据标注与分类工具

[English](README_en.md) · 简体中文

[![License](https://img.shields.io/badge/license-MIT-2f6feb.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/HuangZC0419/Label-fast?color=2f6feb)](https://github.com/HuangZC0419/Label-fast/releases)
[![Python](https://img.shields.io/badge/python-3.12-3776ab.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6.svg)](#)

**面向中文技术文档的离线数据标注与分类平台。** OCR、训练、推理都在本地完成，一个 `start.bat` 起 7 个服务，同一内网的电脑打开浏览器就能用。

它和通用标注工具最不一样的一点：

> **标注能写回原始 PDF。**
>
> 左边在 OCR 转出的 Markdown 上选文本，右边在原版 PDF 上逐行高亮；标完可以导出一份保留原始版式、带高亮与图/表/公式框的「标注版 PDF」。

[观看演示视频（1 分 52 秒，带字幕）](https://github.com/HuangZC0419/Label-fast/releases/tag/v1.0.0) · [快速开始](#快速开始) · [设计笔记](#它在解决什么问题) · [系统架构](#系统架构) · [开发文档](#开发文档)

![混合标注：左侧 Markdown，右侧原 PDF 同步高亮](docs/images/mixed-annotation.jpg)

## 它在解决什么问题

市面上不缺通用标注工具，但中文技术文档（国标/航标、工艺卡、试验报告）有三件事它们大多不管：

1. **文档是被 OCR 重排过的。** 标准 PDF 的一页里常同时有标题、正文、表格、公式和插图；OCR 之后变成 Markdown，原来的分页、换行、页眉页脚全没了。在 Markdown 上选一段话，你很难回答"它在原 PDF 的哪一页、哪一行"。
2. **交付物不总是 JSON。** 工程上要的经常是一份可以直接打印、可以归档的 PDF——高亮在原文上，而不是另存一份重排版文档。
3. **标注和训练是两套系统。** NER 标完数据，要手工导出、清洗、再交给训练脚本；模型训完预标，又是一轮导入导出。

Label-Fast 的取向就是把这三件事补上：

- 混合标注为 OCR 字符、Markdown 文本、原 PDF 坐标建立同一套索引，左侧任意连续选区（跨行、跨段、跨页）都能映射为原 PDF 上的多组矩形；
- 导出「标注版 PDF」时在原文件上叠加高亮和图/表/公式框，页数、页面尺寸、原页面像素内容都保持不变；
- 文本标注结果可以直接进 RoBERTa-CRF 训练与评估，模型也能回到标注界面做规则 + 模型预标。

和通用标注工具的差异：

| | 通用开源标注工具 | Label-Fast |
| --- | --- | --- |
| 文档标注 | 文本片段、图片、PDF 页面，多为分离的视图 | Markdown 与原 PDF 双视图，共用字符级坐标索引 |
| 标注交付 | 导出 JSON/CSV，原文档中的位置丢失 | 额外导出保留原版式的标注版 PDF（逐行高亮 + 图/表/公式框） |
| 模型闭环 | 平台外另行训练 | 标注 → RoBERTa-CRF 训练/评估 → 规则/模型预标，一条链路 |
| 部署 | Docker、云端或企业版 | Windows `start.bat` 一键 7 服务、模型本地化、内网可用 |

## 六个模块

| 模块 | 主要能力 | 路由 |
| --- | --- | --- |
| 文本标注 | 命名实体识别（多类别、项目级重叠策略）、实体关系抽取（有向边） | `/app/text` |
| 图像标注 | 矩形框（多标签、拖拽缩放、快捷键）、图像问答（VQA）语料 | `/app/image` |
| 大模型问答 | 多轮问答语料编写与导入/导出 | `/app/qa` |
| 国标分类 | 参照表校验 + 统计集成（关键词 / kNN / 字符 n-gram 朴素贝叶斯），结果回写 Excel | `/app/classify` |
| 混合标注 | PDF/图片 → MinerU OCR → Markdown；实体、关系、表格、图片、公式标注；AI 辅助；导出 Excel/ZIP/JSONL/标注版 PDF | `/app/mixed` |
| 模型标注 | 文档解析（版式、OCR、公式、表格）；RoBERTa-CRF 训练、继续训练、评估、推理；规则 + 模型快速标注 | `/app/model` |

平台层统一提供项目管理、JWT 登录鉴权、运行时模型缓存与多格式导出；混合标注还提供跨项目文件检索（忽略 `GB_T` / `GB/T` 的写法差异，跳转后自动定位文件）。

## 界面

| 混合标注（左 Markdown，右原 PDF） | 文本标注（NER / 关系抽取） |
| --- | --- |
| ![混合标注](docs/images/mixed-annotation.jpg) | ![文本标注](docs/images/text-annotation.jpg) |

| 图像标注（框选 + VQA） | 模型标注（文档解析 / RoBERTa-CRF） |
| --- | --- |
| ![图像标注](docs/images/image-annotation.jpg) | ![模型标注](docs/images/model-annotation.jpg) |

## 标注版 PDF 是怎么生成的

`export_annotation_overlay_pdf.py` 不重新排版，而是在原 PDF 上叠加。整条链路：

1. **字符级索引**：MinerU `middle.json` 的每个字符保留页码与原始 bbox；按页拼接为连续文本，并记录归一化的字符位置（NFKC、去空白、去公式定界符 `$`）。
2. **定位**：标注文本在索引上做精确子串匹配；失败时用锚点 + `SequenceMatcher` 模糊匹配，保留字符级映射。
3. **多页多框**：一个标注可产出多页、多行的矩形；行聚类、行内按 x 间隙切分、**逐行输出**，不做跨行合并（避免覆盖行间空白）。
4. **跨页与旋转**：MinerU 会把下一页顶部的续接行并入上一页页底的段落块，按"页底块内出现顶部行"识别并归还到下一页（双栏、双页扫描的左右切换不会被误判）；扫描件常见的 `/Rotate 90°` 页面会把显示坐标换算回未旋转坐标，高亮与标签不会整体转 90°。
5. **完整性校验**：每条标注在日志里打印命中字符数、矩形数；部分命中给警告；未命中退到页边提示，不静默丢弃。
6. **叠加输出**：矩形与页边界求交后绘制半透明高亮，另绘图表框与图例；输出 PDF 的页数、页面尺寸与原文件一致。

同一套逻辑也被混合标注后端复用：`GET /api/files/{id}/overlay-pdf`，前端顶栏「导出标注版 PDF」即调用它并交给浏览器下载；OCR 结果按标准号缓存在 `overlay_cache/`，重复导出通常 1–2 秒。

## 最近加入

- **文件分类标签与按标签统计**：可维护全局分类标签（默认「机械装配」，支持新增/删除）；在文件列表打勾即可归类，左上角统计会按标签列出文档数与知识数，并单独展示公式数量
- **文件列表显示国标名称**：每个文件名下方显示中文标准名称——优先取国家标准全文公开系统的官方名称，其次从 OCR 文本（跨行标题、乱序页眉也能拼回）提取
- **标注版 PDF 导出**：原版高亮、逐行映射、跨页归位、公式对齐
- **文件搜索**：顶栏即时下拉，跨项目跳转并高亮目标文件
- **AI 辅助标注**（可选）：按章节聚合文档文本，用 DeepSeek 给出实体/关系建议
- **公式标注修复**：内联公式的 LaTeX 也纳入索引，含公式的标注可以精确命中
- **扫描件旋转页修复**：`/Rotate 90°` 扫描页按显示坐标绘制高亮与标签，双页扫描不再误判跨页
- **目录迁移修复**：历史 UUID 残留目录不再在每次启动时刷错误日志

## 快速开始

**环境**：Windows 10 / 11、conda 环境 `CFwin11`（Python 3.12）、Node.js 18+（仅前端开发需要）、可选 NVIDIA GPU（MinerU 与训练默认使用 CUDA）。

Python 依赖（按需安装对应模块）：

```bat
pip install -r backend\requirements.txt
pip install -r GB_fenlei\backend\requirements.txt
pip install -r mixed_annotation\backend\requirements.txt
pip install -r mixed_annotation\ocr_worker\requirements.txt
pip install -r model_annotation\backend\requirements.txt
```

### 一键启动

双击根目录 `start.bat`（只看端口探测：`start.bat --check`）。脚本会：

1. 探测 7 个端口，被占用时自动 +1 顺延；
2. 用 Windows Terminal 以多标签启动各服务（没有 `wt.exe` 时回退独立窗口）；
3. 先启动模型标注后端做预热，MinerU 健康检查通过后拉起前端；
4. 打印本次实际使用的全部地址。

浏览器打开前端地址（默认 <http://localhost:5175>）。端口可能被占用并顺延，**以启动窗口打印的地址为准**。

| 服务 | 默认地址 | 说明 |
| --- | --- | --- |
| 前端 | <http://localhost:5175> | Vue 3 单页应用 |
| 主后端 API | <http://localhost:3002> | 文本 / 图像 / 问答标注 + SPA 托管 |
| 国标后端 Swagger | <http://localhost:8000/docs> | 航空标准分类 |
| 混合标注后端 | <http://localhost:3200> | 混合标注项目、文件、标注、导出 |
| 模型标注后端 | <http://localhost:8267> | 文档解析、NER 训练 / 推理 |
| OCR Worker | <http://localhost:8870> | 文档转换任务调度 |
| MinerU API | <http://localhost:18000> | 常驻 OCR 服务 |

### 三分钟上手

1. 左侧进入「混合标注」，选择或新建项目，导入 PDF（会排入 OCR 队列，完成后显示"已完成"）；
2. 选中文件：左边是 OCR 转出的 Markdown，右边是原始 PDF；在 Markdown 里选中文字、创建标注；
3. 顶栏点「导出标注版 PDF」，生成后在浏览器下载栏下载；
4. 其他模块入口在左侧导航：文本、图像、问答、国标分类、模型标注。

需要逐个服务调试时，`start.bat` 末尾以注释给出了各服务等价的手动启动命令（含全部环境变量）。

## 系统架构

一个 Vue 3 前端 + 四个独立 FastAPI 后端 + MinerU OCR 引擎。各服务互不耦合，可单独启动调试，也可由 `start.bat` 统一调度。

```mermaid
flowchart LR
    U["浏览器 / 局域网设备"] --> F["Vue 3 前端 :5175<br/>Vite 代理"]
    F -->|/api| A["主后端 :3002<br/>文本 · 图像 · 问答"]
    F -->|/gb-api| B["国标分类后端 :8000"]
    F -->|/mix-api| C["混合标注后端 :3200"]
    F -->|/model-api| D["模型标注后端 :8267"]
    C --> W["OCR Worker :8870"]
    W --> M["MinerU API :18000"]
    D --> M
    C --- S[("项目数据<br/>annotations.json · Markdown · OCR 缓存")]
```

前端遵守「相对路径 + Vite 代理」：`API_BASE` 为空字符串，浏览器只与前端端口通信，接口请求由 Vite 在本机转发；前端以 `server.host: '0.0.0.0'` 启动，同网段设备直接访问前端地址即可。

| 代理前缀 | 转发目标 |
| --- | --- |
| `/api`、`/minimind` | 主后端 `BACKEND_PORT` |
| `/gb-api` | 国标后端 `GB_BACKEND_PORT` |
| `/mix-api` | 混合标注后端 `MIX_BACKEND_PORT` |
| `/model-api` | 模型标注后端 `MODEL_BACKEND_PORT` |

## 数据与模型（不进入 git）

以下目录体积较大或属于运行时产物，已在 `.gitignore` 中排除，部署时随仓库目录拷贝或首次运行生成：

| 目录 | 说明 | 参考体积 |
| --- | --- | --- |
| `mixed_annotation/models/` | MinerU / Torch 离线模型缓存 | 约 2.16 GB |
| `mixed_annotation/ocr_worker/models/` | Paddle 版面与表格模型缓存 | 约 0.25 GB |
| `model_annotation/backend/models/` | RoBERTa 骨干网络与已训练模型 | 约 2.36 GB |
| `mixed_annotation/backend/data/` | 混合标注运行时项目数据 | 随项目增长 |
| `model_annotation/input/`、`model_annotation/output/` | 文档解析输入样例与解析结果 | 约 14 MB / 79 MB |
| `frontend/node_modules/`、`frontend/.npm-cache/` | 前端依赖与缓存 | — |

## 目录结构

```text
数据标注与分类工具/                 # 仓库根（网络代号 Label-Fast）
├─ start.bat                       一键启动 7 个服务（Windows Terminal 多标签，端口自动顺延）
├─ backend/                        主后端：文本 / 图像 / 问答标注 + SPA 托管 + JWT 鉴权
├─ frontend/                       Vue 3 + TypeScript + Vite 6 单页应用
│  ├─ src/modules/gb-fenlei/       航空标准分类前端模块
│  ├─ src/modules/mixed-annotation/ 混合标注前端模块
│  ├─ src/modules/model-annotation/ 模型标注前端模块
│  └─ vite.config.ts               端口与代理配置（全部由环境变量注入）
├─ GB_fenlei/                      航空标准分类模块（独立 FastAPI 后端 + 样例数据）
├─ mixed_annotation/               混合标注模块（后端 + OCR Worker + 离线模型缓存）
├─ model_annotation/               模型标注模块（文档解析 + NER 训练 / 推理）
├─ docs/
│  ├─ images/                      README 截图
│  ├─ deepseek-harness/            设计规格（specs）与实施计划（plans）
│  └─ 数据集标注平台_软件设计文档.md  总体设计
├─ export_annotation_overlay_pdf.py 原 PDF 叠加标注脚本（生成标注版 PDF）
├─ export_annotation_pdfs.py       批量导出每个文件的标注版 PDF
├─ export_annotation_summary.py    标注明细汇总导出
├─ print_pdfs.ps1                  SumatraPDF 批量打印
├─ 软件示例/                        各类标注功能的示例数据
└─ README.md / README_en.md / LICENSE
```

## 开发文档

| 文档 | 内容 |
| --- | --- |
| [docs/数据集标注平台_软件设计文档.md](docs/数据集标注平台_软件设计文档.md) | 平台总体设计：模块划分、接口、部署与前端约定 |
| [docs/deepseek-harness/specs/](docs/deepseek-harness/specs/) | 各期改造的设计规格 |
| [docs/deepseek-harness/plans/](docs/deepseek-harness/plans/) | 对应的分步实施计划 |
| [mixed_annotation/docs/](mixed_annotation/docs/) | 混合标注模块 API 与设计说明 |
| [model_annotation/docs/](model_annotation/docs/) | 模型标注模块设计手册与历史方案 |

各模块的详细说明见模块内 `README.md`：
[GB_fenlei](GB_fenlei/README.md)、[mixed_annotation](mixed_annotation/README.md)、[model_annotation](model_annotation/README.md)。

## 开发与测试

- 混合标注后端：`cd mixed_annotation\backend && pytest tests -q`（当前 342 passed / 95 subtests）
- 前端：`cd frontend && npm run typecheck && npm run build`
- 文档与代码注释使用简体中文；提交信息使用 `feat:` / `fix:` / `docs:` / `chore:` 前缀。

## 常见问题

**启动后端口不是默认值？**
脚本启动前会探测端口并顺延，以启动窗口打印的地址为准。

**MinerU 健康检查失败怎么办？**
`start.bat` 会回退到 subprocess 模式并把 OCR 并发降为 1，功能仍可用，只是转换变慢。常驻 API 起不来通常是模型缓存缺失或显存不足，检查 `mixed_annotation/models/` 是否完整。

**没有独立显卡能用吗？**
可以。把 `start.bat` 中的 `MINERU_DEVICE_MODE` 改为 `cpu`；OCR 与训练会明显变慢。

**局域网其他电脑如何访问？**
前端以 `0.0.0.0` 启动，同一网段访问 `http://<本机IP>:<前端端口>` 即可；接口由本机 Vite 代理转发，无需额外放通后端端口。

## 已知限制

- 本地模型缓存较大（合计约 4.8 GB），首次运行前需要准备；不随仓库分发。
- MinerU 单次处理超长 PDF（如 200+ 页）时显存/内存压力大，建议拆分文件或分批转换。
- AI 辅助标注是可选功能，需要自备 DeepSeek API Key（环境变量 `DEEPSEEK_API_KEY`，或放在已被 `.gitignore` 忽略的根目录 `API.txt`）。
- 目前主要验证 Windows 10/11 + conda 环境；Linux / macOS 尚未系统测试。

## Roadmap

- 超大 PDF 的分块 OCR（按页区间提交 MinerU 并合并结果）
- 更多导出格式（COCO、LLM 微调语料格式等）
- Linux / macOS 启动脚本与 Docker 镜像
- 多用户角色与操作审计
- 更多开箱即用的中文基座模型

## 贡献

Issue 和 PR 都欢迎。提交前请：

1. 说明复现步骤或使用场景；
2. 后端改动跑一遍 `pytest`，前端改动跑 `npm run typecheck` 与 `npm run build`；
3. 遵循现有的中文注释与提交前缀约定。

如果这个项目对你有帮助，欢迎点一个 Star，或者直接开 Issue 提需求与问题。

## License

本仓库的原创代码以 [MIT License](LICENSE) 发布。

第三方组件保持各自的许可证：MinerU（MinerU Open Source License，基于 Apache-2.0 的附加条款，作为可选 OCR 引擎以独立进程调用，源码与模型不随本仓库分发）、PaddleOCR（Apache-2.0）、PyTorch（BSD-3-Clause）、Hugging Face Transformers（Apache-2.0）等。仓库内的示例文档与截图版权归原发布方，仅用于功能演示。

## 致谢

感谢 MinerU、PaddleOCR、Hugging Face、Vue、FastAPI 等开源项目；也感谢所有提出问题和建议的使用者。

## 约定

- 项目正式名称：**数据标注与分类工具**；网络代号 / 仓库名：**Label-Fast**。
- 本仓库开发与维护过程使用 **DeepSeek Harness** 编码助手，本地配置目录为 `.deepseek-harness/`。

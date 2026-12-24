# 技术选型与工程目录

**A1 · 2026-12-24**　基础包、docx、pdf、xlsx 和开发组见 [pyproject.toml](../pyproject.toml)。测试位于 tests，独立安装、渲染核验及计时脚本位于 tests/packaging。

## 1. 运行时与依赖

目标是在无数据库、无模型密钥、无网络的应用进程中读取已归档证据。安装解析器的进程按格式选装依赖。Python 首期限定 `>=3.12,<3.13`，待构建和解析回归通过后再扩版本矩阵。

| 用途 | 首选与初始兼容范围 | 选择依据与替代方案 |
| --- | --- | --- |
| 项目与发布 | uv 管理虚拟环境、依赖、uv.lock 与构建，Hatchling 作为 PEP 517 后端 | 单根 pyproject、单 wheel。Hatchling 明确映射现有 packages 目录，暂不需要多包 workspace |
| 核心类型 | Pydantic ≥2.10 且 <3，标准库 hashlib、datetime | 复用成熟校验、判别联合与 JSON Schema。dataclass 依赖更少，但需另补边界验证和模式导出 |
| PDF 可选组 pdf | pdfminer.six，已测 20260107 | 直接处理文本绘制、字符位置、裁剪与透明度状态，避免二次旋转和引入渲染依赖。ReportLab 与 pypdf 仅用于开发测试。详见[许可与边界](A1.md) |
| DOCX 可选组 docx | python-docx ≥1.2 且 <2 | 按 XML 节点顺序迭代，使用 python-docx 的段落对象与包内 XML 识别修订与未覆盖部件。固定页码需另行渲染验证 |
| XLSX 可选组 xlsx | openpyxl ≥3.1.5 且 <4 | 只读模式保留坐标、类型与公式信息。不能只信维度或缓存结果。数值底层文本必要时按坐标核对工作表 XML，避免浮点重写。pandas 更适合后续分析 |
| Office 预检 | 两个 Office 组均带 defusedxml ≥0.7.1 且 <1、标准库 zipfile | 检查容器、关系和受限 XML。预检器不替换第三方内部解析器，仍需隔离和资源限制 |
| 工程质量 | pytest、Ruff、mypy，按需 Hypothesis | 合成样件、结构校验、类型检查和性质测试。真实浏览器回归由宿主承担 |

具体已测版本和许可见 [候选包报告](A1.md)。未验证完整依赖范围。公开发布前另行核查名称、商标和许可证。

### 解析策略的工程边界

- 格式声明需与容器实际类型一致。定位 Office 主部件时检查 Content Types 和关系，拒绝重复或危险条目名、异常解压量、加密、宏、嵌入、外部关系、DTD 和实体。基于命名空间和元素识别修订，不能依赖 XML 前缀或空格。禁主动内容和外部取件。
- PDF 使用可映射到字符框的文本提取，记录阅读顺序策略与容差。无法将文字与原位置可靠对应则保留缺口。对旋转坐标和裁切框用预标基准验证。不得自动生成图片 OCR 结果补齐。
- 检查依赖与传递依赖的许可证、二进制分发、平台 wheel、已知安全公告和离线安装。尤其要复核 PDF 工具链及原生库。引入 PyMuPDF、商业 OCR、低代码平台或模型前，按实际部署与再分发方式单独检查许可和数据外发条件。
- 自研范围集中在版本关系、格式位置映射、缺口清点、引用校验和兼容回归。文件解码、完整 OOXML 模型、排版引擎、向量引擎、模型推理服务均优先使用成熟组件。

## 2. 单包工程布局

```text
anchora/
├── README.md
├── docs/                       当前评审材料
├── pyproject.toml              项目、可选依赖、开发组、构建与工具配置
├── uv.lock                     金锚开发和回归环境的解析结果
├── packages/
│   └── anchora/                wheel 中的顶层导入包
│       ├── __init__.py         明确导出的稳定入口
│       ├── py.typed
│       ├── contracts.py        值对象、位置联合、归档模式
│       ├── errors.py           稳定码与安全上下文
│       ├── versions.py         文件身份和父关系检查
│       ├── archive.py          JSON 读写
│       ├── evidence.py         提取、人工和复验
│       └── parsing/
│           ├── __init__.py     格式分发、上限和覆盖汇总
│           ├── office.py       共享容器及 XML 预检
│           ├── pdf_layout.py
│           ├── pdf.py
│           ├── docx.py
│           └── xlsx.py
├── examples/
│   ├── evidence_roundtrip.py   保存、重载、重验
│   ├── projection.py          模拟预览与选取
│   ├── pdf_evidence.py         文本行重放
│   └── inspection.py           合成质检接入
└── tests/
    ├── fixtures/               合成材料、预标清单、来源说明
    ├── test_*.py               契约、解析与错误回归
    └── packaging/              干净环境与可选依赖矩阵
```

根项目显式配置 Hatchling wheel 的 packages 为 `["packages/anchora"]`。源码目录不发布为名为 packages 的包。文档、宿主样本与测试数据不进入运行时 wheel。只在不同模块确实需要独立发版或依赖无法共存时拆成多个发行包，再考虑 uv workspace。

## 3. 评审通过后的构建与验证顺序

| 环节 | 拟用命令或检查 | 放行依据 |
| --- | --- | --- |
| 首次锁定 | `uv lock`，审查依赖树、版本与许可，提交 uv.lock | 核心无格式库硬依赖，格式组可以单装或组合安装 |
| 开发与持续集成 | `uv sync --locked --all-extras`，随后用 `uv run --locked --all-extras` 分别运行 ruff check、ruff format --check、mypy、pytest | 锁文件无漂移，完整样件集和类型检查通过 |
| 打包 | `uv build`，检查 sdist 与 wheel 内容，记录产物摘要 | 包含类型标记，公开导入路径正确，无业务代码或私有材料 |
| 消费验证 | 在独立临时环境用 uv 安装同一 wheel，分别测基础包、单格式组和全格式组 | 从非源码目录运行示例。基础包能复验存档，缺解析库只在调用相应解析时失败 |
| 接入 | 宿主用自己的 uv.lock 固定已评审产物和精确依赖 | 两个仓库独立构建，运行时无需相邻源码目录或本机绝对路径 |

A1 不上传公共包仓库。先用受控 wheel 和校验值分发，生产升级保留旧产物及锁文件。库声明兼容范围，宿主自行锁定最终依赖。安全修复即使未改公共 API，也要回放解析差异并记录旧证据可读性。

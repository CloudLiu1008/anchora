ANTHROPIC 与狗不得入内。

# 金锚 Anchora · 用 Python 解析 PDF、DOCX 和 XLSX，复验原文引用

> **当前分支为本机 API 原型。** [需求与架构评审](https://github.com/CloudLiu1008/anchora/blob/api/api/RD.md) · [运行 TypeScript 验证](https://github.com/CloudLiu1008/anchora/blob/api/api/README.md) · [OpenAPI](https://github.com/CloudLiu1008/anchora/blob/api/api/openapi.json)。仅用于合成 XLSX。下方是 [Python SDK](https://github.com/CloudLiu1008/anchora/tree/sdk) 的使用说明。

[English](README.md) · **简体中文** · [中文站](https://cloudliu1008.github.io/anchora/zh/) · [English site](https://cloudliu1008.github.io/anchora/)

同一张表的 C2，昨天写着 **16 GB**，今天改成了 **32 GB**。报告引用的是哪一版？复核人在断网环境下，还能查到当时的原文吗？

**金锚（Anchora）** 是一个用于文档溯源与引用复验的 Python 库。每条引文都关联文件版本、原件 SHA-256 摘要、解析快照和具体位置。保存原件和 JSON 记录后，复核人只安装基础包就能离线复验。

金锚采用源码可见的 [MIT + NO CLAUDE 许可证（MITNC-1.0）](LICENSE)。使用前请阅读适用范围、排除条款及再分发条件。

**分支导航** · [sdk](https://github.com/CloudLiu1008/anchora/tree/sdk) 跟踪通过验收的 Python SDK。[platform](https://github.com/CloudLiu1008/anchora/tree/platform)、[enterprise](https://github.com/CloudLiu1008/anchora/tree/enterprise) 目前仅有设计提案。[分支维护规则](docs/roadmap.md)

## 在本地运行

准备 Git、Python 3.12 和 [uv](https://docs.astral.sh/uv/)。以下命令可在终端或 PowerShell 中执行。首次同步可能需要联网下载依赖，示例使用合成文档，运行时无需网络、密钥或数据库。

```sh
git clone https://github.com/CloudLiu1008/anchora.git
cd anchora
uv sync --locked --all-extras --python 3.12
uv run --frozen --no-sync python examples/inspection.py
```

```text
Inspection: 6 exact matches, 12 cross-version rejections
```

[质检示例](examples/inspection.py)保存一份规格和两版报告，分别引用检测方法与数值。6 条引用都能用各自的原件复验，12 次跨版本核对均被拒绝。

## 引用一个单元格，再换掉原件

将下列代码保存为仓库根目录的 `demo.py`，运行 `uv run --frozen --no-sync python demo.py`。两份工作簿的 C2 不同。第二次核对时，代码保留新版登记记录，故意换入旧版文件。

```python
from pathlib import Path
import anchora as a

samples = Path("tests/fixtures/a1")
raw = (samples / "x2.xlsx").read_bytes()
version = a.register(scope_id="demo", document_id="spec", version_id="v2", format="xlsx", raw=raw)
source = {"scope_id": "demo", "version": version, "raw": raw}
snapshot = a.parse(**source, parse_id="p2")
assert snapshot.status == "complete"

cell = next(b for b in snapshot.blocks if b.locator.address == "C2")
selection = a.Selection(
    version_id=version.version_id,
    parse_id=snapshot.parse_id,
    block_id=cell.block_id,
    start=0,
    end=len(cell.text),
)
citation = a.cite(**source, snapshot=snapshot, selection=selection, evidence_id="e1")
saved = a.load_record(a.dump_record(citation))
result = a.verify(**source, snapshot=snapshot, evidence=saved)
print(saved.locator.address, saved.quote, result.status)

swapped = {**source, "raw": (samples / "x1.xlsx").read_bytes()}
print(a.verify(**swapped, snapshot=snapshot, evidence=saved).reason)
```

```text
C2 32 GB matched
DIGEST_MISMATCH
```

选区限定在一个文本块内，按 Unicode 码点使用左闭右开区间。多工作表场景还需按 `b.locator.sheet` 筛选表名。接入应用时，由宿主鉴权、确定作用域并分配唯一 ID，分别保管原件、版本、快照和引用。每条 JSON 记录用 `dump_record` 写出、`load_record` 读回。

## 支持的格式与定位边界

| 格式 | 能回查的位置 | 需要留意的情况 |
| --- | --- | --- |
| 文本 PDF | 物理页、页内行、以可见页左上角为原点的行框，单位为 pt | 处理正交旋转及裁切。图片区域保留缺口，未提供 OCR，多栏阅读顺序可能有误差 |
| DOCX | 正文序号、标题路径、表格行列和格内段落 | 空段计号。合并表、隐藏文字、页眉页脚等可能产生缺口。未决修订导致整件拒收 |
| XLSX | 工作表名、原始 A1 地址、文本或数值 | 数值保留底层文本。显示格式不确定时可能跳过相关单元格。公式或隐藏表导致整件拒收 |

展示引用前请检查 `snapshot.status`。状态为 `partial` 时，已有可用块，仍需展示 `snapshot.coverage.gaps` 中的缺口。`unreadable` 表示没有可选块。整件拒收时不会产生快照。默认上限包括每件 5 MiB、PDF 60 页、每件 1,500 块、每块 500 个码点。

## 离线复验与 RAG 引用

运行 `uv run --locked --all-extras python examples/review.py` 可离线体验两条流程。质检表读取 XLSX 的检测方法与数值，采购报价读取 DOCX 的规格与含税价格。两者共用关键词检索、字段提取、出处复验与人工复核接口。可选的 SQLite 账本记录任务接管、预算预留和待对账状态。样例采用确定性回调和模拟复核人。

[结构化提取与模型适配](docs/extraction.md) · [任务执行与恢复](docs/runtime.md) · [可运行的双场景示例](examples/review.py)

### 受限解析和可撤销的复核权限

Windows 或 Linux 上，安装 XLSX 扩展可运行[独立质检示例](examples/lab.py)，安装 DOCX 扩展可运行[设备售后示例](examples/service.py)。两者都使用[有资源上限的解析子进程](docs/isolation.md)。[受控复核](docs/access.md)支持分角色访问、撤权、在同一事务中保存回执与决定状态，并要求调用方核实材料是否仍然适用。

恢复旧 SQLite 副本可能恢复已经撤销的权限。可选的[离线恢复与版本回退](docs/recovery.md)使用独立保存的任务状态和清退记录核对备份，新库默认无授权。

[本地模型对照实验](docs/evaluation.md)显示，规则与模型都可能从作废报告中准确摘出数字。业务方需要先确认版本、状态和适用范围，引用一致本身无法证明可以采纳。

在检索增强生成（RAG）应用里，可为检索片段保留版本、快照和文本块 ID。生成答案后，先把引文映射回原块中的连续选区，再调用 `cite`。复核时用 `verify` 核对归档记录。金锚支持单份授权快照内的关键词检索。访问授权、外部生成和引文是否支持业务结论由调用方负责。

| 复验结果 | 含义 |
| --- | --- |
| `matched` | 原件和受信档案中的引文、出处一致 |
| `mismatch` | 核对失败，具体原因见 `result.reason` |
| `unavailable` | 缺少原件、版本或快照 |
| `not_applicable` | 具名人工摘录，保留录入信息，不参加自动核验 |

复验依赖受信存储，无法证明作者身份、材料真实性或业务结论。处理不受信任的上传文件前，应将解析器放到有资源限制的隔离进程中。

## 接入独立项目

在克隆的 SDK 目录中构建 wheel，并为写入端和复核端创建两个新环境。写入端从当前目录安装 XLSX 扩展，复核端仅安装基础 wheel。项目代码可放在仓库之外。首次准备环境可能需要联网。

```sh
uv build --wheel --python 3.12 --out-dir dist
uv venv --python 3.12 .writer
uv venv --python 3.12 .reader
uv pip install --python .writer ".[xlsx]"
uv pip install --python .reader dist/anchora-0.2.0-py3-none-any.whl
```

在 Windows 上分别使用 `.writer/Scripts/python.exe` 和 `.reader/Scripts/python.exe`，Linux 上使用 `.writer/bin/python` 和 `.reader/bin/python`。原件不存在时，调用方应显式传入 `raw=None`，同时保留版本、快照和引用。

在已同步依赖的仓库中，可以执行下面两条命令验证进程重启。首条命令需使用尚不存在的输出目录。第二个进程只读取已保存的原件、版本、快照和引用。接入时可参考[质检示例](examples/inspection.py)和[接口契约](docs/contract.md)。

```sh
uv run --frozen --no-sync python examples/inspection.py create demo-archive
uv run --frozen --no-sync python examples/inspection.py replay demo-archive
```

## 按需安装与常见问题

本仓库提供 Python 证据 SDK **0.2.0**，归档模式 **1.0**。参见[支持范围、升级检查与正式版条件](docs/release.md)。从源码目录安装时，可以把同步命令中的 `--all-extras` 换为 `--extra pdf`、`--extra docx` 或 `--extra xlsx`。仅回放归档可运行 `uv sync --locked --no-dev`。执行下方全部示例和测试前，请恢复全格式及开发依赖。

| 现象 | 处理方法 |
| --- | --- |
| `ADAPTER_MISSING` | 同步对应格式的依赖，并在同一环境运行示例 |
| `INVALID_SPAN` | 按提取原文计算区间，跨块引用需分别创建 |
| `LIMIT_EXCEEDED` | 查看 `exc.safe_context["limit"]`，解析时不能放宽登记上限 |
| `VERSION_MISMATCH` | 引用属于另一个版本，按引用找回原来登记的版本与快照 |
| `SOURCE_UNAVAILABLE` | 原件、版本或快照缺失时，相应参数显式传 `None`，结果为 `unavailable` |
| `DIGEST_MISMATCH` 或 `PARSE_MISMATCH` | 找回当时的原件和快照，重新解析会产生独立记录 |

## 运行示例与测试

```sh
uv run --frozen --no-sync python examples/pdf_evidence.py tests/fixtures/pdf-v1
uv run --frozen --no-sync python examples/projection.py tests/fixtures/a1
uv run --frozen --no-sync python examples/evidence_roundtrip.py tests/fixtures/v1
uv run --frozen --no-sync pytest -q
```

[PDF 引用](examples/pdf_evidence.py) · [预览与选取](examples/projection.py) · [归档重放](examples/evidence_roundtrip.py) · [合成样件与预标](tests/fixtures/a1/expected.json)

**中文工程文档** · [接口契约](docs/contract.md) · [需求与限额](docs/RD.md) · [技术选型](docs/technology.md) · [验收规格](docs/acceptance.md) · [A1 验收报告（rc1）](docs/A1.md) · [路线](docs/roadmap.md)

# Anchora 0.2.0 support and release criteria

金锚首版支持 Python 3.12 上的离线证据链。范围由 [R01–R09](RD.md)、[归档契约 1.0](contract.md)和[验收表](acceptance.md)共同定义。支持承诺限下列证据核心。请锁定版本，保留原件、归档和依赖锁。

## Supported interfaces

The supported surface is the root `anchora` API. Use `register`, `parse`, `cite`, `verify`, `record_manual`, `dump_record` and `load_record` with the documented public types and errors. Keep files and archives in trusted storage. A verified quote establishes consistency with a specific archived snapshot. Business validity, authorization and original authenticity require independent checks.

| 需求 | 独立验收 | 首版承诺及限制 |
| --- | --- | --- |
| R01 | A01–A04 | 注册检查字节、声明与上限。容器结构、加密、公式和修订等还需解析检查。注册成功不能代表整件可读 |
| R02 | A05–A06 | 版本与父关系独立。作用域内 ID 唯一、父版本实际存在由调用方保证 |
| R03 | A07–A10 | 文本 PDF 行框、DOCX 正文和简单表格、XLSX 单元格。保留适配器版号，重新解析另建快照 |
| R04 | A11–A13 | 可读范围、缺口与失败原因。部分可读不能推断全件完整 |
| R05 | A14–A17 | 逐码点区间、原件和归档绑定。错版、错域、篡改、缺档各自处理 |
| R06 | A18 | 具名人工记录始终与自动引用分开 |
| R07 | A19–A20、C03 | 四类归档只走公开编解码。旧档回放与前后两版新档互读分别测试 |
| R08 | A21–A23 | 基础包离线使用，三种格式按需安装。正式部署单独负责源文件和操作系统隔离 |
| R09 | A24–A26 | 展示行与真实选区分开，质检独立运行。仅验证组合方式 |

Optional modules remain experimental. They ship in the same wheel, with separate tests and compatibility decisions. Do not import private helpers. Do not use a checkout as evidence of an installed package.

| 模块 | 必过回归 | 仍由应用承担 |
| --- | --- | --- |
| extraction、workflow、runtime | B01–B06、C01–C02 | 原文授权、业务适用性、模型质量、供应商限额和人工决定 |
| isolation、access | B07–B11 | 身份来源、文件与网络隔离、存储加密和外部副作用 |
| recovery | B12–B15 | 停写、独立最新状态、备份来源、外部审计与数据销毁 |

## Release gates

1. Run the locked Windows and Linux test suites. Every applicable case must pass. Explain platform-specific skips and run each skipped platform check on its native OS. Independently check PDF line boxes against Poppler. Keep [the historical A1 measurements](A1.md) separate from current results.
2. Check the release file list, metadata, lock and hashes. Run the installed wheel in five environments, including the base-only reader. Replay the fixed archive fixtures and check all expected positions, gaps, rejections and invalid quote decisions. A wrong acceptance, data leak or unexplained compatibility change blocks release.
3. Exercise rc1 → 0.2.0 → rc1 in isolated environments. Require identical root exports, signatures and model schemas under the same pins. Replay newly created XLSX evidence in both directions. Check current grants, pending charges and receipts independently of the archive test.
4. Before the stable cut, have a developer outside the implementation exercise the package and documentation alone. Record a successful create, persist, restart and verify cycle, a wrong-version refusal and an explanation of a missing source. Keep the test artifacts synthetic. Rebuild the final version with its own metadata and repeat the applicable checks. Automated examples cannot establish independent usability.
5. Decide application deployment separately. No customer data is required for SDK acceptance. Production readiness, measured reviewer time, live authorization and commercial value require their own evidence.

## Independent onboarding check

A separate Codex session worked from the public RC1 checkout at [d281038](https://github.com/CloudLiu1008/anchora/commit/d28103860bb125daa807f8cd9370d890d51da619), its public docs and examples. It built the wheel and used separate writer and base-only reader environments. Three synthetic workbooks had a distractor sheet and the same target cell. Two versions contained identical quotes. After a restart all three original citations matched. Both swapped byte streams and both wrong versions failed. Missing original bytes produced `unavailable`. Restoring the original produced a match. This is an independent AI integration check. Human onboarding time and production use remain unmeasured.

## Upgrade notes

A custom low-level writer can submit a correctly hashed but invalid receipt. RC1 checks receipt structure and whole-block policy again during review. Recheck historical decisions made through custom writers before using them. No historical decision is silently changed. Malformed pending receipts should be cancelled by an authorized operator and regenerated. A valid reported token count survives refusal, truncation or a malformed message. Missing or inconsistent usage still needs reconciliation. Never replay a billable call to reconstruct a charge.

Rollback tests cover data compatibility. Versions through a3 lack these decision and billing fixes. Pause approvals and metered work before reverting. Keep the latest database and external state. Never activate an old raw database copy. See [recovery](recovery.md).

## Reproduce

Use a clean checkout or the extracted source distribution with the lock. Supply both verified wheels for the last check. The installation matrix needs a populated uv cache for offline execution. Release content checks also require a Git checkout. The raster comparison needs pdftoppm on PATH.

```sh
uv sync --locked --all-extras --python 3.12
uv run --frozen --no-sync python -m pytest -q
uv run --frozen --no-sync python tests/packaging/check_pdf_render.py
uv run --frozen --no-sync python -m hatchling build -t wheel
uv run --frozen --no-sync python tests/packaging/check_wheel.py dist/anchora-0.2.0-py3-none-any.whl
uv run --frozen --no-sync python tests/packaging/check_upgrade.py dist/anchora-0.2.0rc1-py3-none-any.whl dist/anchora-0.2.0-py3-none-any.whl
```

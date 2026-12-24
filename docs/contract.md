# 金锚 Python 接口与数据契约

**A1 · 归档 1.0 候选**　公开入口均在 `anchora`，同步调用，不隐式落盘。支持文本 PDF、DOCX 正文及简单表格、XLSX 简表。适配器依赖与验收结果见 [A1 记录](A1.md)。

## 1. 调用面

以下为接口签名约定。参数按名称传递，`raw` 是完整原始 bytes。版本、解析和证据 ID 由受信调用方分配并在对应作用域内唯一。单元与块 ID 由适配器在快照内分配，不能直接采用客户端提供的身份、父记录或解析结果。

| 函数 | 返回 | 前置条件和行为 |
| --- | --- | --- |
| `register(scope_id, document_id, version_id, format, raw, parent=None, limits=默认)` | FileVersion | 仅检查长度、声明格式枚举、文件头和父版本关系，计算摘要。parent 为已保存 FileVersion，限同域同文件且非自身。候选元数据不代表容器已通过预检 |
| `parse(scope_id, version, parse_id, raw, limits=None)` | ParseSnapshot | 省略时继承注册上限，显式传完整配置只能逐项保持或收紧。在加载适配器前拒绝放宽。记录实际生效的限制，拒收不发布快照 |
| `cite(scope_id, version, raw, snapshot, selection, evidence_id)` | ExtractedEvidence | 按完整绑定链校验，取出一个连续片段，位置和引文由包生成。部分可读时只接受可定位块 |
| `record_manual(scope_id, evidence_id, source_label, location_text, quote, actor_id, recorded_at, version=None)` | ManualEvidence | 必填项非空，若有版本则须同域。保留手填内容，不查询解析结果 |
| `verify(scope_id, version, raw, snapshot, evidence)` | Verification | 对已存引用重复核对，返回 matched、mismatch、unavailable 或 not_applicable。禁止搜寻相同文字替代失败引用 |

`verify` 中 version、raw、snapshot 可显式传空以表示缺档。先检查证据归属，人工记录不做自动核验。提取记录缺档返回 unavailable，不等于 mismatch。输入结构不合法、越域或加载未知模式抛出契约错误，调用者不得据此展示匹配。一次操作多条选取时，宿主可在同一个请求中复用只读原件和快照，所有条目通过才提交。

## 2. 类型、字段和不变量

公开记录为冻结值对象，集合为有序不可变序列。持久化使用 UTF-8 JSON，字段名 snake_case。每个独立存储的 FileVersion、ParseSnapshot、ExtractedEvidence、ManualEvidence 含 `schema_version="1.0"` 和 `scope_id`。表中问号表示可空且缺省为空，其他字段必填。ID 为区分大小写的非空字符串，最长 128 个 ASCII 字符，限字母、数字、点、下划线和连字符。ID 不表达存储路径或授权。

| 记录 | 字段 | 校验规则 |
| --- | --- | --- |
| Limits | max_bytes、max_pages、max_parts、max_expanded_bytes、max_rows、max_columns、max_blocks、max_chars、max_nodes | 正整数，默认值及硬上限见 [RD §3.2](RD.md)。各项须同时满足，禁止补齐已归档策略中的缺失字段 |
| FileVersion | document_id、version_id、parent_version_id?、format、sha256、size_bytes、limits | 固化完整注册上限。format 为 pdf / docx / xlsx。摘要为原始字节 SHA-256 的 64 位小写十六进制。不得以文本摘要替代 |
| ParseSnapshot | parse_id、version_id、sha256、format、producer、limits、blocks、coverage、status | 版本及原件摘要与 FileVersion 一致。快照内 block_id 唯一，引用的覆盖单元必须存在 |
| Producer | package_version、adapter、adapter_version、dependencies、options | dependencies 为有序的依赖名与精确版本对，options 为影响提取的有序设置名与字符串值对，均按名称排序且不重复。宿主另外保存运行环境和锁文件标识 |
| Block | block_id、unit_id、locator、text | 非空且非纯空白。text 保存提取结果，不默认折叠空格、改大小写或转换全半角。块按读取顺序排列 |
| Selection | version_id、parse_id、block_id、start、end | 必须属同一快照，区间为零基左闭右开，满足 0 ≤ start < end ≤ len(text)，禁止负数、越界和纯空白。非法整数范围为 INVALID_SPAN，附加跨块字段和损坏归档为 INVALID_INPUT |
| ExtractedEvidence | kind=extracted、evidence_id、version_id、sha256、parse_id、block_id、start、end、locator、quote | quote 必须逐码点等于切片，locator 必须等于块位置。身份链、坐标、区间和引文均参与校验 |
| ManualEvidence | kind=manual、evidence_id、version_id?、source_label、location_text、quote、actor_id、recorded_at | 时间为带时区的 RFC 3339，保存为 UTC。quote 限 500 码点，保留空格。不得携带 parse_id、block_id 或自动验证标记。无电子原件时来源说明仍必填 |
| Verification | status、reason? | matched 无原因。其余状态必须带原因。该结果仅对本次提供的档案有效，不作为永久可信标志 |

**没有旧记录的自动升级路径。** 缺失来源的历史摘录由宿主标注 legacy_unverified。没有录入人就不能补造 ManualEvidence。模型生成候选也不得直接作为人工摘录。

**复验信任前提。** 宿主必须按已授权的 evidence_id 从自己的只读档案加载引用，按引用加载快照和文件版本。不能接受客户端提交的整条记录。将选区改到另一个内容相同的位置并同时改写全部关联字段，可能构成另一条内部一致的引用。识别对已存记录的整体替换依赖宿主的写入控制和审计。

### 2.1 位置联合类型

| kind | 位置字段 | 约定 |
| --- | --- | --- |
| pdf_line | page、line、bbox、page_width、page_height | 物理页、页内行号从 1 起。按旋转校正后可见页左上角为原点，x 向右，y 向下，单位 pt。bbox 为 [x0,y0,x1,y1]，边界有限、正面积且在页内。无法可靠映射则登记缺口 |
| docx_paragraph | body_index、heading_path | body_index 从 1 起，计正文直接子段落和表格，包含空段落。标题路径可为空数组。无页码字段 |
| docx_cell | body_index、row、column、paragraph、heading_path | 表的位置沿用正文序号，表内行、列、格内段落从 1 起。仅普通矩形单元格，合并、嵌套结构未可靠映射时按表登记缺口 |
| xlsx_cell | sheet、address、value_kind | 原工作表名、无美元符的大写 A1 地址，value_kind 为 text 或 number。空格不挤占其他格的地址。数值取可回读的底层数值文本，不承诺复原 Excel 显示样式 |

界面标签由宿主格式化。位置只在所属版本和快照中有意义。跨段、跨格、跨页时分别创建引用，由宿主维护组合顺序。展示分隔符、补齐的表头或推断的单位不得进入原始引文。

PDF 取 MediaBox 与 CropBox 交集，计入 UserUnit 和顺时针 Rotate，先变换到可见页面坐标再合并相邻字符。同一物理页的所有块必须报告相同页宽和页高。line 指该页按内容流顺序得到的可引用行段编号，不是视觉排序或印刷行号。bbox 覆盖整个行段，Selection 在其文本中按码点选取。对同文块按物理页和块 ID 区分。覆盖原因与不可见文字处理见 [A1 记录](A1.md)。

DOCX 按直接子段落和表格计号，空段与格内空段均占位置。标题按可解析的大纲级别更新，标题本身计入路径。隐藏或不确定的段落整段排除，显式分页与分栏同样处理，避免数值拼接。普通换行保留 LF，制表符保留 TAB。表格位置取物理行列，整表合并、嵌套或网格不可靠时记 complex_table。附属内容按 part 记录。不渲染分页。

XLSX 适配器 2 对隐藏轴、默认隐藏行和合并表登记 complex_table，不输出该表的块。条件格式所覆盖的非空格登记 unsupported_formatting，无法界定范围时保守跳过整表。行列继承样式同样保守处理。单元格公式一律拒收，不读取缓存值。

### 2.2 覆盖规则

Coverage 包含 `units` 和 `gaps`。Unit 为 `unit_id, kind, index, label?, state`。kind 分别取 pdf_page、docx_body、xlsx_sheet、part、unknown。一个 PDF 物理页、一个 DOCX 正文顶层段落或表格、一个工作表各为一个单元，index 在各 kind 内从 1 起。额外检测到的非正文部件单独登记 part 单元。Gap 为 `unit_id, reason, region?`，region 是可选的范围说明文本，只用于展示，不能用作证据位置。无法确定整体边界时增加 unknown 单元，不臆造总数。

- state 可取 read、empty、partial、unread。read 表示指定提取范围可读。empty 仅用于确认无内容的结构。partial 同时有可用块和缺口，unread 只有缺口。partial 和 unread 必须有原因。read 不得有缺口。无文字层的 PDF 页保守记为 unread。
- 缺口原因包括 no_text、image_region、unsupported_part、complex_table、ambiguous_layout、unsupported_formatting、unit_error、unknown_extent。可隔离的单元失败才用 unit_error。容器损坏、安全限制和总资源超限不能降级为局部缺口。
- status 按优先级推导。零可用块为 unreadable，保留完整清单。否则有任一缺口为 partial，其余为 complete。complete 仅针对已声明的技术提取范围。用户未选择的内容、业务缺附件和解析器未读分别记录。
- 输出前核对清点的单元总数、索引连续性和块归属。对未知边界不能报 complete。整件拒收或运行故障没有 ParseSnapshot，宿主另记失败事件。

## 3. 具体示例

合成附件快照 P1 中，块 B7 位于“配置”工作表 C2，text 为 `内存 32 GB`。投影可显示整行，提交时只选择 C2。以下是完整的选择请求值对象和预期的引文结果摘要，其他身份字段由服务端档案提供。

```json
{"version_id":"V1","parse_id":"P1","block_id":"B7","start":3,"end":8}
```

- cite 返回 kind=extracted、quote=`32 GB`、locator 为 xlsx_cell / 配置 / C2 / text。改成另一快照 P2 即使仍有 B7 且文本相同，原引用也不能通过该快照复验。
- 若值在同一块出现两次，必须提交具体选区。Python 按 Unicode 码点计数，浏览器原生字符串下标为 UTF-16 码元。宿主在边界换算，服务端复核精确切片。先做 trim、NFKC 或换行合并后得到的位置无效。
- 手填“32 GB”即使与 C2 相同也只产生 manual。无法访问原件时，原 extracted 保持原类型，当前复验状态为 unavailable。

## 4. 失败协议

可预期错误统一为 `AnchoraError(code, stage, retryable, safe_context)`。safe_context 只允许格式、计数、限额、数字位置和不含业务数据的内部关联 ID。不得透传第三方异常、文件名、路径、表名、引文、输入值或校验库原始错误。客户端文案和 HTTP 状态由宿主决定。

| 阶段 | 稳定码 | 处理要求 |
| --- | --- | --- |
| 契约 | INVALID_INPUT、UNSUPPORTED_SCHEMA、ADAPTER_MISSING、LIMIT_RELAXED | 修正参数或部署，禁止自动重试。放宽注册上限为 LIMIT_RELAXED |
| 注册与解析 | EMPTY_INPUT、FORMAT_MISMATCH、UNSUPPORTED_FORMAT、LIMIT_EXCEEDED、ENCRYPTED、UNSAFE_CONTENT、UNRESOLVED_REVISION、FORMULA、HIDDEN_SHEET、CORRUPT_INPUT | 拒收整件，不给片段。LIMIT_EXCEEDED 标明限额种类 |
| 绑定与选取 | SCOPE_MISMATCH、INVALID_PARENT、VERSION_MISMATCH、DIGEST_MISMATCH、PARSE_MISMATCH、BLOCK_MISSING、INVALID_SPAN | 停止，禁止跨域回显或回退文本匹配 |
| 运行 | PARSER_FAILURE | 无可交付结果，记录安全事件。默认不重试，宿主确认临时原因后再发起新尝试 |

verify 按第 6 节顺序检查，首个不一致作为 mismatch 原因，复用上表绑定码并增加 LOCATOR_MISMATCH、QUOTE_MISMATCH。缺档原因为 SOURCE_UNAVAILABLE，人工原因为 MANUAL。越域始终优先拒绝。进程超时或被终止由宿主记录，包无法保证返回错误对象。

## 5. 兼容与发布

- **包版本**拟从 0.1.0 开始。0.x 的次版本允许不兼容变化，修订版保留公开签名与错误语义。哪怕只调整提取顺序，也要更新 adapter_version、说明样例差异、重跑契约。宿主按测试通过的精确版本锁定。
- **归档契约**独立编号。记录经显式类型的 JSON 序列化和严格反序列化，不使用 pickle。首个读取器只读 1.0，拒绝未知字段和未知判别值。可选新增字段升契约次版本，新读取器须兼读旧版，先部署读端再启用新写端。破坏性修改升主版本，提供双读或显式迁移和回滚演练。
- **历史重现**以旧快照为准。读取、验证旧快照不要求安装原格式库。重新执行旧解析须使用原依赖和配置。迁移另存新产物并保留映射，禁止原地覆盖。宿主业务版本独立演进。

## 6. K1–K3 的强制约束

**K1**　节点按输入结构计，不按展开后的空网格计。XLSX 跨表累计实际 row 与 c 节点（含空节点），DOCX 按段落、表行、单元格累计。1,500 行各含 40 格时计 61,500 个节点，超出默认值。Office 解压量按每个唯一条目的未压缩字节数计一次。PDF 按内容流执行次数累计解码后字节，节点计入执行的内容流、字符、图像和绘制路径段，另按页、块、字符数检查。策略属于已登记版本，另一个消费者从归档即可恢复。

**K2**　唯一公开归档通道为 `dump_record(record) -> bytes`、`load_record(data: bytes) -> Record`。顶层 JSON 对象包含 record_type（file_version / parse_snapshot / extracted / manual）、schema_version、scope_id 和表中字段。证据另带同值 kind。只接受至多 16 MiB 的严格 UTF-8，无 BOM，任何层次禁止重复键、额外字段、非有限数、非法枚举或孤立代理码点。完整上限字段必须落盘。可空字段省略或 null 等价，写出统一为 null。时间输入限定带秒、可选 1–6 位小数、Z 或 ±HH:MM 的 RFC 3339 文本，归一为 UTC Z。对象键排序，序列为 JSON 数组，读取后为元组，所有嵌套值冻结。Producer 的 dependencies、options 形如 `[["a","1"],["b","2"]]`，按键严格递增，无重复。未知模式版本为 UNSUPPORTED_SCHEMA，超长 LIMIT_EXCEEDED，其余损坏 INVALID_INPUT。不得直接使用底层库的反序列化或免校验复制作为归档入口。

**K3**　XLSX Unit 必填独立的 sheet，工作簿内忽略大小写唯一，Locator 精确匹配原名。其他单元不得有 sheet。PDF 页号、DOCX body_index 必须等于所属单元 index，定位类型必须与格式一致。同一正文单元不得混合段落与表格。part、unknown 只能 unread。禁止空清单、悬空关系、重复单元 ID、重复位置、伪造状态和超出快照限制的块。构造和加载执行相同约束。跨记录核对时验证快照的上限、格式及证据位置类型，格式错配为 FORMAT_MISMATCH。

对已通过结构检查的记录，verify 优先检查所有已提供记录的域（包括人工路径），然后依次处理人工、缺档、版本、摘要与原件长度、格式、策略、解析 ID、块、区间、位置和引文。异域抛 SCOPE_MISMATCH，其他跨记录冲突返回 mismatch。cite 遇绑定冲突抛对应错误。manual 若绑定版本只声明来源，不自动校验内容。matched 的含义仅为“与归档摘录一致”。

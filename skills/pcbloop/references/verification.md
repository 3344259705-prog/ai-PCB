# 嘉立创只读核验

在安装的 `pcbloop` 目录或源码 `skills/pcbloop` 下运行。脚本使用 Python 3.11+ 标准库。输出含工程证据，重定向到工程的私有证据目录。`verify.py` 退出码 `0` 表示所选检查通过，`1` 表示发现差异、被阻断或检查尚不足，`2` 表示输入无效。保存原始输入及运行结果，便于复查。

## 身份、保存点和写前重读

通过官方 easyeda-api skill 找到实际桥接端口和窗口，按 [嘉立创操作注意事项](easyeda.md) 核实目标。以下命令中的端口与 ID 都要换成本次实际值，文件路径使用用户指定的检查点。

```bash
python scripts/probe_easyeda.py --port 49620 --window WINDOW_ID --project PROJECT_UUID --document PCB_UUID --type PCB --checkpoint path/to/saved.epro2 --include-source > before.json
python scripts/probe_easyeda.py --port 49620 --window WINDOW_ID --project PROJECT_UUID --document PCB_UUID --type PCB --checkpoint path/to/saved.epro2 > current.json
python scripts/verify.py guard before.json current.json
```

- 采集脚本只连接显式端口的本机桥接，验证服务和指定窗口，在读取活动文档源码前后核对身份。`--type SCHEMATIC_PAGE` 用于原理图页。能力字段表示运行时方法存在，具体调用仍须核对版本、签名和文档范围。
- `source_sha256` 对活动文档原文取哈希，`saved_sha256` 对指定原生文件取哈希。另核对检查点确实由同一目标保存且可恢复。跨文档同步时，为每个受影响文档核对身份和适用基线；完整工程归档另行比对。
- `current.json` 必须来自紧邻执行的新采集。写前发现哈希变化、身份漂移或超时，先回读当前状态和新人工编辑，再在有效授权下重新规划。探测与写入是分开的步骤，可能存在并行编辑窗口。写后要按实际差异核对。

## 原理图与 PCB 网表

分别对已确认范围的原理图和 PCB 调用官方 `sch_Netlist.getNetlist('JLCEDA')`、`pcb_Net.getNetlist('JLCEDA')`。保存实际编译输出中的 JSON 对象到两个文件。多页与层次工程先确认导出覆盖目标板全部页面和实例。两份导出须对应同一工程范围和本轮快照。

```bash
python scripts/verify.py netlist schematic-netlist.json pcb-netlist.json
```

- 用编译后的完整位号和原始引脚号匹配。重复位号先核层次。独立报告器件缺失、结构属性、普通属性、引脚差异和规则段变化；报告中的 `pass` 仅指已比较的器件身份和引脚网络分配。引脚缺失、额外物理焊盘或不同引脚编号需对照实际封装与映射。
- 大小写不同的网络单独列为待核对。只有已用当前网表、导线与焊盘归属核实的别名才通过 `--aliases aliases.json` 提供，例如 `[ {"schematic":"Vbus_S", "pcb":"VBUS_S", "evidence":"review/pad-and-track-audit.json"} ]`。观察到的网络分裂或合并继续报告。
- 网表提示出现时先导出同步预览，按器件、引脚、属性、规则/网络类分组。仅获准同步说明时，在隔离副本应用最小批准范围，排除导线网络及规则同步，随后核 PCB 保护项，并在保存、复开后按相同范围重跑 DRC。

## 原生 PCB 保护项

改后重新采集 `after.json`，包含 `--include-source`。同一项目和 PCB 的单文档原生记录会按类型、原生 ID 和有效版本比较。默认核对所有有效记录，包括焊盘网、线孔、Fill/NetTie、实际铺铜、板框、规则和未知类型。历史 `{"doc": ..., "source": ...}` 抓取也可比较。

```bash
python scripts/verify.py protect before.json after.json
python scripts/verify.py protect before.json after.json --allow-attributes approved-attributes.json --expect-records expected-records.json
```

- `--allow-attributes` 只接受对照已批准预览填好的 `[{"type":"COMPONENT", "id":"NATIVE_ID", "attribute":"Description"}]`。支持 `Name`、`Description`、`FootprintDescription`，独立 `ATTR` 还需保持隐藏且只改值，或是已批准的隐藏属性增删。审批另行记录在案。
- `--expect-records` 用于一段走线等已审定的具体记录差异。每项填 `type`、`id`、`before_sha256` 和 `after_sha256`，新增或删除一侧用 `null`。哈希来自已审定候选差异。核对最终记录与候选同时检查是否有范围外变更。临时 ID 不稳定时，先用隔离副本验证并人工复核对应几何和连通性。
- 自动重算的泪滴、合并的走线、改变 ID 的对象仍会列为差异。仅在证明前后网络、几何、连接组及允许的精度后，才认定等价。原生记录核对、铜几何连通性、封装库内容与整工程归档各自提供不同范围的证据。

## DRC 结果

保留原生报告后填入以下 JSON 证据字段。`scope` 记录运行范围及计数级别，`rules_sha256` 对实际规则和检查开关清单取哈希，`revision_sha256` 对被检查的确切文件或已保存快照取哈希。

```json
{
  "cad": "EasyEDA",
  "checker_version": "actual-version",
  "document": "project-id/pcb-id",
  "scope": "full board, errors, all enabled checks recorded separately",
  "rules_sha256": "actual-sha256",
  "revision_sha256": "actual-sha256",
  "run": "complete",
  "counts": {"clearance": 0, "connection": 0, "netlist": 1}
}
```

执行 `python scripts/verify.py drc after-drc.json --against before-drc.json`。`run` 取 `complete`、`not_run`、`incomplete` 或 `truncated`。未运行时 `counts` 为 `null`，达到报告限制时写实际 `limit`，截断的计数只代表已报告部分。只有同一 CAD、版本、文档、范围和规则的完整报告才比较分类数量。具体对象与证据仍随原生报告保存。

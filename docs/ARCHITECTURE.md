# CircuitPkg（芯积木）系统架构与数据契约设计

## 一、核心设计原则

1. **数字-物理双闭环**：打破 AI 硬件工具“只画不测、只聊不改”的局限，用真实万用表（UT61E+）与示波器（Tektronix SCPI）实测数据驱动迭代优化。
2. **确定性内核 + 多模型推理分离**：
   * 图解析、公式计算、E24/E96 标称值匹配、位号冲突消解、原子快照回滚、SCPI/HID 波形指标提取均由**确定性 Python 引擎**执行（0 幻觉）；
   * 模块语义边界识别、跨手册设计意图解读、复杂实测偏差根因诊断与改版策略规划交给**标准化多模型 Agent 层**（统一 OpenAI-Compatible 协议，轻松跑通 10+ 厂商横评）。
3. **无硬件 100% 可复现**：HIL 层严格采用统一接口（`InstrumentBackend`），支持 `ut61eplus` / `scpi_scope` 真机实时采数与 `replay` 离线实测数据包无缝切换。

---

## 二、端到端系统架构图

```mermaid
flowchart TD
    User["开发者 / AI Agent 宿主 (CLI / SKILL.md)"] --> Core["CircuitPkg Orchestrator"]

    subgraph EDA["1. 双引擎 EDA 访问层"]
        EPRJ[".eprj3 纯文本解析 & 原子快照"]
        CLI["lceda-pro CLI Bridge (--ext-uuid eda)"]
    end

    subgraph PKG["2. 开源模块挖矿与参数化移植层"]
        Extract["子电路提取 & 手册公式反推\n(输出 .hwpm + 公式拆解卡)"]
        Param["确定性阻容重算 + 立创现货料号匹配\n+ 位号/网络防冲突重映射"]
        Inject["原理图写入 + PCB 黄金相对坐标落位\n+ ERC/DRC 回归门禁"]
    end

    subgraph HIL["3. 真实仪表硬件在环层 (HIL)"]
        DMM["UT61E+ USB-HID 驱动\n(电压 / 电流 / 对地阻值)"]
        Scope["SCPI 示波器驱动 (Tektronix 等)\n(纹波 Vpp / 过冲 / 波形 CSV / 截屏)"]
        Replay["Replay 离线录制回放后端\n(评委无硬件 100% 复现)"]
    end

    subgraph AI["4. 多模型诊断与闭环优化层 (10+ 厂商)"]
        Agent["跨手册与实测数据联合推理 Agent"]
        BranchA["焊接/装配异常 → 画布高亮导测"]
        BranchB["设计裕量不足 → 生成 Rev2 补丁写回重验"]
        BranchC["全部达标 → 签发 Real-Hardware Verified 认证"]
    end

    Core --> EDA
    EDA --> Extract --> Param --> Inject
    HIL -->|"标准化 HilReport JSON"| Agent
    EDA -->|"CircuitIR 拓扑 & 电源树"| Agent
    Agent --> BranchA --> CLI
    Agent --> BranchB --> Inject
    Agent --> BranchC
```

---

## 三、四大强类型核心数据契约

1. **`CircuitIR`（工程统一中间表示）**：
   * 元件列表（位号、立创 LCSC 料号、封装、参数值、原理图/PCB 坐标）
   * 网表图（网络名、连接引脚列表、识别出的电源轨与电压域）
   * 电源树拓扑（源头 → 稳压器/开关级 → 负载节点）
2. **`ModulePkg`（`.hwpm` 参数化开源硬件模块包）**：
   * `manifest.json`：来源开源工程信息、输入/输出规格边界（如 `Vin_max`、`Iout_max`）、可调参数及确定性计算公式（如 `Vout = Vref * (1 + R_top / R_bot)`）、必测测试点清单
   * `schematic_subcircuit.json`：标准化内部元件、相对连接拓扑与对外端口声明（`VIN`, `VOUT`, `GND`, `EN`）
   * `pcb_relative_layout.json`：以核心 IC 为原点的黄金相对封装坐标与关键回路约束
   * `formula_card.md`：人类可读的《大神设计公式拆解卡》
   * `verification_badge.json`：可选实板仪表实测认证记录（含 UT61E+/Tektronix 波形摘要）
3. **`HilMeasurement`（标准实测数据包）**：
   * `instrument`（型号、模式 `live`/`replay`、时间戳）
   * `rails`（各电源轨目标值 vs UT61E+ 实测空载/带载电压、对地阻值、电流）
   * `waveforms`（示波器通道、纹波 `Vpp`、过冲百分比、采样率与 CSV 路径）
   * `verdict`（逐项 PASS / FAIL 及偏差幅度）
4. **`PatchPlan`（受限白名单原子修复/改版计划）**：
   * 仅允许确定性安全动作：`insert_subcircuit`、`update_component_value`、`replace_lcsc_part`、`add_decoupling_cap`、`remap_net`、`highlight_pcb_components`
   * 执行前必经：物理安全边界检查 → `.eprj3` 原子快照 → `--dry-run` 预览 → 写入重载 → 原生 ERC/DRC 验收（新增违例即自动回滚）。

---

## 四、代码目录映射（`src/circuitpkg/`）

* `cli.py`：统一 CLI 入口（`doctor` / `extract` / `install` / `verify` / `optimize` / `bench`）
* `cli_bridge/`：`lceda-pro` 客户端探测、安全会话隔离、`invoke --ext-uuid eda`、高亮与导图封装
* `eprj3/`：`.eprj3` 目录结构解析器、`CircuitIR` 与电源树构建、原子快照与回滚
* `extractor/`：开源工程子电路切分、公式反推、`.hwpm` 打包与《设计拆解卡》生成
* `transplanter/`：阻容参数重算（E24/E96 标准值匹配）、立创料号查询、位号/网络防冲突注入与 PCB 相对落位
* `hil/`：全新原创仪表驱动抽象层（`ut61eplus.py`、`scpi_scope.py`、`replay.py`、`metrics.py`）
* `agent/`：多厂商大模型统一适配器（OpenAI-Compatible + 原生适配）与诊断/优化 Prompt 编排
* `reporter/`：中文 Markdown / HTML 报告、硬件 Diff 对比与波形可视化图表
* `benchmark/`：10+ 家大模型厂商同一测试集自动化横评跑测与日志归档器

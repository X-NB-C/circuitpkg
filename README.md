# CircuitPkg（芯积木）

> **面向嘉立创EDA 的开源硬件模块参数化移植与真实仪表在环（HIL）闭环优化 AI Agent**
>
> 参赛话题：`#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

[![Track](https://img.shields.io/badge/赛道-AI%20Agent%20赛道-blue)]()
[![EDA](https://img.shields.io/badge/嘉立创EDA-lceda--pro%20CLI%20%2B%20.eprj3-orange)]()
[![HIL](https://img.shields.io/badge/真实仪表在环-UT61E%2B%20%7C%20Tektronix%20SCPI%20%7C%20Replay-purple)]()
[![Python](https://img.shields.io/badge/Python-3.11+-green)]()
[![License](https://img.shields.io/badge/License-MIT-lightgrey)]()

---

## 核心理念：让开源硬件“活”起来，让 AI 硬件告别“纸上谈兵”

**CircuitPkg（芯积木）** 打通了 **开源 `.eprj3` 工程 → 参数化跨板移植 → 真实实验台万用表/示波器实测 → AI 反哺自动优化改版** 的完整数字-物理双闭环：

1. **开源挖矿 & 公式解剖（`extract`）**：解析嘉立创EDA `.eprj3` 工程，抽取可复用子电路模块（`.hwpm`）与 PCB 黄金相对坐标，自动反推关键阻容计算公式并生成《设计公式拆解卡》；
2. **参数化重算 & 跨板移植（`install`）**：按新电压/电流/引脚约束确定性重算外围阻容、匹配立创现货料号、自动防位号/网络冲突写入目标 `.eprj3` 并复跑 ERC/DRC；
3. **真实仪表硬件在环实测（`verify`）**：内置轻量开源仪表适配层，支持 **UT61E+ 万用表（USB-HID）** 与 **Tektronix 等标准 SCPI 示波器** 实时采数，同时内置真实录制的 **Replay 离线回放包**，无实体仪器亦可 100% 一键复现；
4. **实测反哺 AI 诊断与自动改版（`optimize`）**：
   * 若为焊接/装配异常：基于 `.eprj3` 电源树反推根因，经 `lceda-pro` **在嘉立创EDA画布直接高亮可疑焊盘引导排障**；
   * 若为设计/参数裕量不足（如实测纹波或带载压降超标）：自动生成优化补丁写回 Rev2 `.eprj3` 并通过 ERC/DRC 回归验收；
   * 全项达标后自动签发 **`Real-Hardware Verified`** 实板认证报告。

---

## 仓库目录结构

```text
circuitpkg/
├── README.md                       # 项目主说明（本文档）
├── LICENSE                         # MIT 开源协议
├── pyproject.toml                  # Python 工程配置与 circuitpkg CLI 入口
├── docs/
│   ├── ACCEPTANCE.md               # 目标验收表（核心目标权重与验收标准）
│   └── ARCHITECTURE.md             # 系统架构与 CircuitIR / .hwpm / HIL 数据契约
├── src/circuitpkg/
│   ├── cli.py                      # 命令行入口（doctor / inspect / extract / install / verify / optimize / bench）
│   ├── cli_bridge/                 # lceda-pro CLI 探测、会话隔离、format validate 与 API 桥接
│   ├── eprj3/                      # .eprj3 纯文本解析器、电源树重建与原子快照回滚
│   ├── extractor/                  # 开源模块挖矿、公式反推与 .hwpm 打包器
│   ├── transplanter/               # E24/E96 参数重算、安全红线校验、防冲突注入与 PCB 相对落位
│   ├── hil/                        # 开源仪表驱动（UT61E+ / Tektronix SCPI / Replay 离线回放）
│   ├── agent/                      # 跨手册与实测数据联合推理 Agent（统一适配 10+ 厂商模型）
│   ├── reporter/                   # 中文 Markdown / HTML 报告、硬件 Diff 与波形图表
│   └── benchmark/                  # 10+ 家大模型厂商同一测试集自动横评器
├── skills/circuitpkg/              # 兼容主流 AI Agent 宿主的 SKILL.md
├── packages/                       # 沉淀并经验证的 .hwpm 参数化开源硬件模块包
├── cases/                          # 可运行测试案例（含真实仪器录制的 Replay 数据包）
├── benchmarks/                     # 多厂商大模型横向实测日志与汇总表
├── hardware/                       # 实板打样原理图、Gerber、焊接与 UT61E+/泰克实测数据
├── video/                          # 演示视频分镜与素材
└── tests/                          # 单元测试与集成测试
```

---

## 环境要求与快速开始

* **嘉立创EDA专业版桌面客户端**：`V4.1.70` 及以上（推荐 `V4.1.118+`，内置 `lceda-pro` CLI）
* **Python**：`3.11+`
* **路径规范**：请将本仓库与 `.eprj3` 工程置于纯英文、无空格短路径下

```bash
# 1. 克隆并安装本地可编辑包
git clone https://github.com/X-NB-C/circuitpkg.git
cd circuitpkg
python -m pip install -e .

# 2. 探测本机嘉立创EDA CLI 状态
circuitpkg doctor

# 3. 解析 .eprj3 工程并列出可提取的子电路模块
circuitpkg inspect path/to/board.eprj3
circuitpkg extract path/to/board.eprj3 --list

# 4. 提取子模块为 .hwpm 包并生成《设计公式拆解卡》
circuitpkg extract path/to/board.eprj3 --module U4 --out ./packages/my_ldo
```

---

## 核心技术文档

* 目标验收表：[docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)
* 系统架构与数据契约：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

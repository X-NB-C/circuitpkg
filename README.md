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

## 核心理念：让立创开源广场“活”起来，让 AI 硬件告别“纸上谈兵”

**CircuitPkg（芯积木）** 打通了 **立创开源广场 `.eprj3` 工程 → 参数化跨板移植 → 真实实验台万用表/示波器实测 → AI 反哺自动优化改版** 的完整数字-物理双闭环：

1. **开源挖矿 & 公式解剖（`extract`）**：解析立创开源广场高质量 `.eprj3` 工程，抽取可复用子电路模块（`.hwpm`）与 PCB 黄金相对坐标，自动反推关键阻容计算公式并生成《大神设计公式拆解卡》；
2. **参数化重算 & 跨板移植（`install`）**：按你的新电压/电流/引脚约束确定性重算外围阻容、匹配立创实时现货基础库料号、自动防位号/网络冲突写入目标 `.eprj3` 并复跑 ERC/DRC；
3. **真实仪表硬件在环实测（`verify`）**：从零编写全新开源仪表适配层，支持 **UT61E+ 万用表（USB-HID）** 与 **Tektronix 等标准 SCPI 示波器** 实时采数（同时内置真实采集的 **Replay 离线回放包**，无仪器也能 100% 一键复现！）；
4. **实测反哺 AI 诊断与自动改版（`optimize`）**：
   * 若为焊接/装配异常：基于 `.eprj3` 电源树反推根因，经 `lceda-pro` **在嘉立创EDA画布直接高亮可疑焊盘引导排障**；
   * 若为设计/参数裕量不足（如实测纹波或带载压降超标）：自动生成优化补丁写回 Rev2 `.eprj3` 并通过 ERC/DRC 回归验收；
   * 全项达标后自动签发 **`Real-Hardware Verified`** 实板认证报告，反哺开源社区！

---

## 仓库目录结构

```text
circuitpkg/
├── README.md                       # 项目主说明（本文档）
├── pyproject.toml                  # Python 工程配置与 circuitpkg CLI 入口
├── docs/
│   ├── PROPOSAL.md                 # 报名立项申报书（直接对应官网审核要素）
│   ├── ACCEPTANCE.md               # 目标验收表（7 项加权指标 + 5 个测试案例）
│   ├── ARCHITECTURE.md             # 系统架构与 CircuitIR / .hwpm / HIL 数据契约
│   ├── ROADMAP.md                  # 10 周冲奖作战计划与硬件/软件分工
│   ├── MARKETPLACE_AUDIT.md        # 立创扩展广场全量 259 款插件竞品排查证明
│   └── COMPETITION_INTEL.md        # 官方规则、本机 CLI 能力与 10 条铁律速查
├── src/circuitpkg/
│   ├── cli.py                      # 命令行入口（doctor / extract / install / verify / optimize / bench）
│   ├── cli_bridge/                 # lceda-pro CLI 探测、会话隔离、高亮与 API 桥接
│   ├── eprj3/                      # .eprj3 纯文本解析器、电源树重建与原子快照回滚
│   ├── extractor/                  # 开源模块挖矿、公式反推与 .hwpm 打包器
│   ├── transplanter/               # 参数重算、立创现货选料、防冲突注入与 PCB 相对落位
│   ├── hil/                        # 全新原创仪表驱动（UT61E+ / Tektronix SCPI / Replay 回放）
│   ├── agent/                      # 跨手册与实测数据联合推理 Agent（统一适配 10+ 厂商模型）
│   ├── reporter/                   # 中文 Markdown / HTML 报告、硬件 Diff 与波形图表
│   └── benchmark/                  # 10+ 家大模型厂商同一测试集自动横评器
├── skills/circuitpkg/              # 兼容主流 AI Agent 宿主的 SKILL.md
├── packages/                       # 沉淀并经实板认证的 .hwpm 参数化开源硬件模块包
├── cases/                          # 5 个可运行测试案例（含真实仪器录制的 Replay 数据包）
├── benchmarks/                     # 10+ 家大模型厂商横向实测日志与汇总表
├── hardware/                       # 实板打样原理图、Gerber、焊接与 UT61E+/泰克实拍数据
├── video/                          # 三屏联动演示视频脚本、素材与 Remotion 工程
└── tests/                          # 单元测试与集成测试
```

---

## 环境要求与快速开始

* **嘉立创EDA专业版桌面客户端**：`V4.1.70` 及以上（推荐 `V4.1.118+`，内置 `lceda-pro` CLI）
* **Python**：`3.11+`
* **路径规范**：请置于纯英文、无空格短路径下（如 `F:\Desktop\Antigravity\circuitpkg`）

```bash
# 1. 进入项目目录并安装本地可编辑包
cd F:/Desktop/Antigravity/circuitpkg
py -m pip install -e .

# 2. 探测本机嘉立创EDA CLI 状态
circuitpkg doctor
```

---

## 项目核心文档

* 报名立项申报书：[docs/PROPOSAL.md](docs/PROPOSAL.md)
* 目标验收表：[docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)
* 系统架构设计：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
* 259 款扩展竞品排查报告：[docs/MARKETPLACE_AUDIT.md](docs/MARKETPLACE_AUDIT.md)
* 10 周冲奖作战计划：[docs/ROADMAP.md](docs/ROADMAP.md)

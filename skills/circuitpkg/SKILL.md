---
name: circuitpkg
description: "面向嘉立创EDA专业版（.eprj3 + lceda-pro CLI）的开源硬件模块挖矿、公式解剖、参数化跨板移植，以及 UT61E+/Tektronix SCPI 真实仪表在环（HIL）诊断与闭环改版优化 Agent Skill。"
---

# CircuitPkg（芯积木）Agent Skill

## 适用场景

1. 从立创开源广场 `.eprj3` 工程提取可复用子电路模块，并反推关键阻容计算公式；
2. 按新电压/电流/引脚约束重算外围器件并无损移植到目标 `.eprj3`（含原理图与 PCB 黄金相对坐标）；
3. 接入 UT61E+ 万用表、Tektronix 等 SCPI 示波器（或离线真实录制 Replay 数据包），以真实物理数据驱动故障画布高亮定位或自动改版优化 `.eprj3`。

## 执行铁律

1. 动手前先运行 `circuitpkg doctor` 确认本机 `lceda-pro` CLI 状态；
2. 绝不操作用户手开会话（`origin:"user"`），CLI 自建会话用完必须 `--destroy` 关闭；
3. 任何写入操作前必须创建 `.eprj3` 原子快照，支持 `--dry-run` 预览，改后重跑 ERC/DRC 若新增违例立即回滚；
4. 遇到超芯片物理耐压/电流极限的移植请求，必须明确拦截告警，严禁盲目修改。

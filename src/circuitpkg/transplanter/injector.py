"""Live `.eprj3` transplant executor via `lceda-pro` CLI with atomic snapshot & DRC rollback gate."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from circuitpkg.cli_bridge.client import EasyEdaCliClient
from circuitpkg.eprj3.parser import parse_eprj3, resolve_eprj3_path
from circuitpkg.eprj3.snapshot import create_snapshot, restore_snapshot
from circuitpkg.transplanter.conflict import TransplantPlan, build_transplant_plan

_JS_RESOLVE_DOCS_HELPER = r"""
async function resolveProjectDocs() {
  for (let i = 0; i < 20; i++) {
    try { await eda.dmt_Project.waitForReady(); } catch (e) {}
    const boards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
    if (boards.length > 0 && boards[0].schematic && boards[0].schematic.uuid) {
      return {
        schematicUuid: boards[0].schematic.uuid,
        pcbUuid: boards[0].pcb ? boards[0].pcb.uuid : null,
      };
    }
    const schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
    if (schs.length > 0 && schs[0].uuid) {
      const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
      return {
        schematicUuid: schs[0].uuid,
        pcbUuid: pcbs.length > 0 ? pcbs[0].uuid : null,
      };
    }
    await new Promise(r => setTimeout(r, 500));
  }
  return null;
}
"""

_JS_GET_SCH_DRC = _JS_RESOLVE_DOCS_HELPER + r"""
const docs = await resolveProjectDocs();
if (!docs) return { ok: false, error: 'PROJECT_DOCS_NOT_READY' };
const schInfo = await eda.dmt_Schematic.getSchematicInfo(docs.schematicUuid);
const pages = (schInfo && schInfo.page) || [];
if (pages.length === 0) return { ok: false, error: 'NO_SHEET' };
const tabId = await eda.dmt_EditorControl.openDocument(pages[0].uuid);
await eda.dmt_EditorControl.waitForDocumentReady(tabId);
const raw = await eda.sch_Drc.check(true, false, true);
const list = Array.isArray(raw) ? raw : [];
const errors = list.filter(v => {
  const t = String((v && v.type) || '').toLowerCase();
  return t.includes('error') || t.includes('fatal');
});
return {
  ok: true,
  schematicUuid: docs.schematicUuid,
  pcbUuid: docs.pcbUuid,
  sheetCount: pages.length,
  totalViolations: list.length,
  errorCount: errors.length,
  errors: errors.slice(0, 20),
};
"""

_JS_INJECT_SCHEMATIC = _JS_RESOLVE_DOCS_HELPER + r"""
const args = __CLI__.args;
const docs = await resolveProjectDocs();
if (!docs) throw new Error('Target project schematic not ready after waiting');
const schUuid = docs.schematicUuid;
const pageUuid = await eda.dmt_Schematic.createSchematicPage(schUuid);
await eda.dmt_Project.waitForReady();
const tabId = await eda.dmt_EditorControl.openDocument(pageUuid);
if (!tabId || !(await eda.dmt_EditorControl.waitForDocumentReady(tabId))) {
  throw new Error('Failed to open new schematic page');
}

const sysLibUuid = await eda.lib_LibrariesList.getSystemLibraryUuid();
const placed = [];
const wireResults = [];

for (const item of args.components) {
  let dev = null;
  if (item.lcsc_part) {
    try {
      const found = await eda.lib_Device.searchByProperties({ supplierId: item.lcsc_part }, undefined, undefined, undefined, 5, 1);
      if (Array.isArray(found) && found.length > 0) dev = found[0];
    } catch (e) {}
    if (!dev) {
      try {
        const res = await eda.lib_Device.getByLcscIds(item.lcsc_part);
        if (Array.isArray(res) && res.length > 0) dev = res[0];
        else if (res && res.uuid) dev = res;
      } catch (e) {}
    }
  }
  if (!dev || !dev.uuid) {
    placed.push({ designator: item.new_designator, lcsc: item.lcsc_part, ok: false, reason: 'DEVICE_NOT_FOUND' });
    continue;
  }

  const ref = { libraryUuid: dev.libraryUuid || sysLibUuid, uuid: dev.uuid };
  const comp = await eda.sch_PrimitiveComponent.create(
    ref,
    item.sch_x,
    item.sch_y,
    undefined,
    0,
    false,
    true,
    true
  );
  const primId = comp.getState_PrimitiveId();
  const modifyOpts = { designator: item.new_designator };
  if (item.recalculated && item.value) {
    modifyOpts.name = item.value;
  }
  await eda.sch_PrimitiveComponent.modify(primId, modifyOpts);

  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(primId);
  let wiredCount = 0;
  if (Array.isArray(pins) && pins.length > 0) {
    // Compute pin centroid so every wire stub extends strictly OUTWARD away from the component body
    const pinCoords = pins.map(pin => ({
      pin,
      pinNum: String(pin.getState_PinNumber ? pin.getState_PinNumber() : (pin.pinNumber || '')),
      px: Number(pin.getState_X ? pin.getState_X() : pin.x),
      py: Number(pin.getState_Y ? pin.getState_Y() : pin.y),
    }));
    const cx = pinCoords.reduce((acc, p) => acc + p.px, 0) / pinCoords.length;
    const cy = pinCoords.reduce((acc, p) => acc + p.py, 0) / pinCoords.length;

    for (const p of pinCoords) {
      const targetNet = item.remapped_nets[p.pinNum];
      if (!targetNet) continue;
      const vx = p.px - cx;
      const vy = p.py - cy;
      let dx = 0, dy = 0;
      if (Math.abs(vx) >= Math.abs(vy)) {
        dx = vx >= 0 ? 25 : -25;
      } else {
        dy = vy >= 0 ? 25 : -25;
      }
      const ex = p.px + dx;
      const ey = p.py + dy;
      try {
        await eda.sch_PrimitiveWire.create([p.px, p.py, ex, ey], targetNet);
        if (eda.sch_PrimitiveAttribute && eda.sch_PrimitiveAttribute.createNetLabel) {
          await eda.sch_PrimitiveAttribute.createNetLabel(ex, ey, targetNet);
        }
        wiredCount += 1;
      } catch (we) {
        wireResults.push({ designator: item.new_designator, pin: p.pinNum, net: targetNet, err: String(we) });
      }
    }
  }
  placed.push({
    designator: item.new_designator,
    orig: item.orig_designator,
    lcsc: item.lcsc_part,
    primId,
    wiredPins: wiredCount,
    ok: true,
  });
}

const saved = await eda.sch_Document.save();
if (eda.sch_Document.waitForAllDocsConsistent) {
  await eda.sch_Document.waitForAllDocsConsistent().catch(() => {});
}
const rawDrc = await eda.sch_Drc.check(true, false, true);
const drcList = Array.isArray(rawDrc) ? rawDrc : [];
const drcErrors = drcList.filter(v => {
  const t = String((v && v.type) || '').toLowerCase();
  return t.includes('error') || t.includes('fatal');
});

return {
  ok: true,
  pageUuid,
  saved: Boolean(saved),
  placedCount: placed.filter(p => p.ok).length,
  failedCount: placed.filter(p => !p.ok).length,
  placed,
  wireErrors: wireResults.slice(0, 20),
  schDrcTotal: drcList.length,
  schDrcErrorCount: drcErrors.length,
  schDrcErrors: drcErrors.slice(0, 20),
};
"""

_JS_SYNC_AND_PLACE_PCB = _JS_RESOLVE_DOCS_HELPER + r"""
const args = __CLI__.args;
const docs = await resolveProjectDocs();
if (!docs || !docs.pcbUuid) {
  return { ok: true, skipped: true, reason: 'NO_PCB_IN_PROJECT' };
}
const pcbUuid = docs.pcbUuid;
const tabId = await eda.dmt_EditorControl.openDocument(pcbUuid);
if (!tabId || !(await eda.dmt_EditorControl.waitForDocumentReady(tabId))) {
  throw new Error('Failed to open PCB document');
}

const imported = await eda.pcb_Document.importChanges(undefined, true);
const allComps = await eda.pcb_PrimitiveComponent.getAll();
const byDes = {};
for (const c of allComps || []) {
  const d = c.getState_Designator ? c.getState_Designator() : null;
  if (d) byDes[d] = c;
}

const moved = [];
for (const item of args.components) {
  if (item.pcb_target_x_mil === null || item.pcb_target_y_mil === null) continue;
  const target = byDes[item.new_designator];
  if (!target) {
    moved.push({ designator: item.new_designator, ok: false, reason: 'NOT_IN_PCB' });
    continue;
  }
  const pid = target.getState_PrimitiveId();
  await eda.pcb_PrimitiveComponent.modify(pid, {
    x: item.pcb_target_x_mil,
    y: item.pcb_target_y_mil,
    rotation: item.pcb_angle || 0,
  });
  moved.push({
    designator: item.new_designator,
    x: item.pcb_target_x_mil,
    y: item.pcb_target_y_mil,
    angle: item.pcb_angle || 0,
    ok: true,
  });
}

const saved = await eda.pcb_Document.save();
let drcSummary = null;
try {
  const rawPcbDrc = await eda.pcb_Drc.checkDetailed();
  const list = Array.isArray(rawPcbDrc && rawPcbDrc.errors)
    ? rawPcbDrc.errors
    : (Array.isArray(rawPcbDrc) ? rawPcbDrc : []);
  const byType = {};
  for (const e of list) {
    const k = String((e && (e.errorType || e.ruleName)) || 'Unknown');
    byType[k] = (byType[k] || 0) + 1;
  }
  drcSummary = {
    totalViolations: list.length,
    byType,
    sample: list.slice(0, 10),
  };
} catch (e) {
  drcSummary = { error: String(e) };
}

return {
  ok: true,
  imported: Boolean(imported),
  saved: Boolean(saved),
  movedCount: moved.filter(m => m.ok).length,
  moved,
  pcbDrc: drcSummary,
};
"""


@dataclass(slots=True)
class TransplantResult:
    ok: bool
    dry_run: bool
    rolled_back: bool
    snapshot_dir: str | None
    plan: dict[str, Any]
    baseline_sch_errors: int | None = None
    after_sch_errors: int | None = None
    sch_inject_result: dict[str, Any] | None = None
    pcb_sync_result: dict[str, Any] | None = None
    format_validation: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def execute_transplant(
    package_dir: str | Path,
    target_project: str | Path,
    param_overrides: dict[str, str] | None = None,
    port_overrides: dict[str, str] | None = None,
    series: str = "E96",
    anchor_mil: tuple[float, float] | None = None,
    dry_run: bool = False,
    sync_pcb: bool = True,
    verify: bool = True,
    cli_path: str | None = None,
    headless: bool = False,
) -> TransplantResult:
    """Plan and optionally execute a full snapshot-protected `.hwpm` → `.eprj3` transplant via `lceda-pro`."""
    project_root, eprj3_file = resolve_eprj3_path(target_project)
    target_ir = parse_eprj3(eprj3_file)

    plan: TransplantPlan = build_transplant_plan(
        package_dir=package_dir,
        target_ir=target_ir,
        param_overrides=param_overrides,
        port_overrides=port_overrides,
        series=series,
        anchor_mil=anchor_mil,
    )

    if dry_run:
        return TransplantResult(
            ok=True,
            dry_run=True,
            rolled_back=False,
            snapshot_dir=None,
            plan=plan.to_dict(),
        )

    client = EasyEdaCliClient(cli_path)
    doc_check = client.doctor()
    if not doc_check.ok or not (isinstance(doc_check.value, dict) and doc_check.value.get("connected")):
        return TransplantResult(
            ok=False,
            dry_run=False,
            rolled_back=False,
            snapshot_dir=None,
            plan=plan.to_dict(),
            error="嘉立创EDA专业版客户端未连接（doctor connected=false）。请先打开客户端后重试，或使用 --dry-run 离线预览。",
        )

    snapshot_dir = create_snapshot(eprj3_file)
    session_id: str | None = None
    baseline_errors: int | None = None
    after_errors: int | None = None
    sch_res_val: dict[str, Any] | None = None
    pcb_res_val: dict[str, Any] | None = None
    fmt_results: dict[str, Any] = {}

    try:
        open_res = client.open_project(eprj3_file, headless=headless)
        if not open_res.ok or not isinstance(open_res.value, dict) or not open_res.value.get("sessionId"):
            raise RuntimeError(f"无法通过 lceda-pro 打开工程: {open_res.error or open_res.raw_stdout}")
        session_id = str(open_res.value["sessionId"])

        # 1. Baseline schematic DRC count
        base_res = client.invoke(session_id, _JS_GET_SCH_DRC, timeout_ms=60000)
        if base_res.ok and isinstance(base_res.value, dict) and base_res.value.get("ok"):
            baseline_errors = int(base_res.value.get("errorCount", 0))
        else:
            baseline_errors = 0

        # 2. Inject components & pin net stubs into a clean schematic sheet
        payload_args = {"components": [asdict(c) for c in plan.components]}
        inj_res = client.invoke(session_id, _JS_INJECT_SCHEMATIC, args=payload_args, timeout_ms=180000)
        if not inj_res.ok or not isinstance(inj_res.value, dict) or not inj_res.value.get("ok"):
            raise RuntimeError(f"原理图注入失败: {inj_res.error or inj_res.raw_stdout}")
        sch_res_val = inj_res.value
        after_errors = int(sch_res_val.get("schDrcErrorCount", 0))

        if not sch_res_val.get("saved"):
            raise RuntimeError("原理图保存未返回 saved:true，触发安全回滚。")
        if int(sch_res_val.get("failedCount", 0)) > 0:
            raise RuntimeError(f"有 {sch_res_val.get('failedCount')} 颗器件未能从立创库放置，触发安全回滚。")

        # 3. Optional PCB sync & golden relative layout placement
        if sync_pcb:
            pcb_res = client.invoke(session_id, _JS_SYNC_AND_PLACE_PCB, args=payload_args, timeout_ms=180000)
            if not pcb_res.ok or not isinstance(pcb_res.value, dict):
                raise RuntimeError(f"PCB 同步与相对落位失败: {pcb_res.error or pcb_res.raw_stdout}")
            pcb_res_val = pcb_res.value

        # Allow bidirectional folder sync to flush to disk before closing session & running format validate
        time.sleep(2.0)

    except Exception as exc:
        if session_id:
            client.close_session(session_id, destroy=True)
            session_id = None
        restore_snapshot(snapshot_dir, eprj3_file)
        return TransplantResult(
            ok=False,
            dry_run=False,
            rolled_back=True,
            snapshot_dir=str(snapshot_dir),
            plan=plan.to_dict(),
            baseline_sch_errors=baseline_errors,
            after_sch_errors=after_errors,
            sch_inject_result=sch_res_val,
            pcb_sync_result=pcb_res_val,
            error=str(exc),
        )
    finally:
        if session_id:
            client.close_session(session_id, destroy=True)

    # 4. Post-write verification gate (`format validate` + no new schematic DRC errors + pin-by-pin netlist equivalence)
    gate_failed_reason: str | None = None
    netlist_mismatches: list[dict[str, Any]] = []
    if verify:
        if baseline_errors is not None and after_errors is not None and after_errors > baseline_errors:
            gate_failed_reason = f"原理图新增 DRC 错误（写入前 {baseline_errors} → 写入后 {after_errors}），已自动回滚快照。"

        updated_ir = parse_eprj3(eprj3_file)
        # Verify 100% pin-by-pin net equivalence on PCB readback when PCB sync ran
        if sync_pcb and pcb_res_val and not pcb_res_val.get("skipped"):
            for spec in plan.components:
                comp = updated_ir.components.get(spec.new_designator)
                if not comp:
                    netlist_mismatches.append({"designator": spec.new_designator, "error": "COMPONENT_MISSING"})
                    continue
                for pin_num, expected_net in spec.remapped_nets.items():
                    actual_net = comp.nets.get(pin_num)
                    if actual_net != expected_net:
                        netlist_mismatches.append(
                            {
                                "designator": spec.new_designator,
                                "pin": pin_num,
                                "expected": expected_net,
                                "actual": actual_net,
                            }
                        )
            if netlist_mismatches and gate_failed_reason is None:
                gate_failed_reason = (
                    f"网表逐脚核验失败（{len(netlist_mismatches)} 处不一致，例如 {netlist_mismatches[0]}），已自动回滚快照。"
                )

        for src_file in [*updated_ir.schematic_files, *updated_ir.pcb_files]:
            vres = client.format_validate(src_file, lenient=True)
            fmt_results[Path(src_file).name] = {
                "ok": vres.ok,
                "error": vres.error,
                "summary": (vres.value.get("summary") if isinstance(vres.value, dict) else vres.value),
            }
            if not vres.ok and gate_failed_reason is None:
                gate_failed_reason = f"源码校验失败 ({Path(src_file).name}): {vres.error}"

    if gate_failed_reason:
        restore_snapshot(snapshot_dir, eprj3_file)
        return TransplantResult(
            ok=False,
            dry_run=False,
            rolled_back=True,
            snapshot_dir=str(snapshot_dir),
            plan=plan.to_dict(),
            baseline_sch_errors=baseline_errors,
            after_sch_errors=after_errors,
            sch_inject_result=sch_res_val,
            pcb_sync_result=pcb_res_val,
            format_validation=fmt_results,
            error=gate_failed_reason,
        )

    return TransplantResult(
        ok=True,
        dry_run=False,
        rolled_back=False,
        snapshot_dir=str(snapshot_dir),
        plan=plan.to_dict(),
        baseline_sch_errors=baseline_errors,
        after_sch_errors=after_errors,
        sch_inject_result=sch_res_val,
        pcb_sync_result=pcb_res_val,
        format_validation=fmt_results,
    )

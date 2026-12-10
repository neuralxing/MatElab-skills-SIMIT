#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从 MatElab 导出接口抓取模板的真实 schema（字段类型、必填、下拉备选项）。

原理：/eln_api/export 返回的记录结构里，每个模块/字段都带 type/required/options
元数据。取同模板的任意一条已有记录即可还原模板全貌。

    python -X utf8 fetch_template.py --config matelab.yaml --uid XY101-20260924-01
    python -X utf8 fetch_template.py --config matelab.yaml --uid PROBE-xxxx --eln "晶体生长记录"

产物默认写到 <项目根>/.matelab/template_schema.json。build_record.py /
upload_record.py 会自动读取并做上传前校验：未知模块/字段报错（防静默丢弃）、
下拉备选项以模板为准覆盖配置里的手抄版本。

模板刚建还没有记录时，先跑 check_template.py --keep 造一条探针记录，
用它抓完 schema 再删探针。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from matelab_client import MatElabClient, MatElabError, load_config  # noqa: E402

# 级联选项可能是多级（children 嵌套），递归摊平成 value 列表
def flatten_options(options: Any) -> List[str]:
    out: List[str] = []
    if not isinstance(options, list):
        return out
    for opt in options:
        if not isinstance(opt, dict):
            if opt is not None:
                out.append(str(opt))
            continue
        value = opt.get("value")
        if value is not None:
            out.append(str(value))
        out.extend(flatten_options(opt.get("children")))
    return out


def extract_schema(item: Dict[str, Any], *, eln: str, template: str,
                   uid: str) -> Dict[str, Any]:
    """把一条导出记录还原成模板 schema。

    结构：
      modules.<模块名> = {"type": "form",  "fields": {字段: {type, required, options}}}
      modules.<模块名> = {"type": "table", "columns": {列: type}}
      modules.<模块名> = {"type": "richtext" | "chart" | ...}
    """
    modules: Dict[str, Any] = {}
    for mod in item.get("data") or []:
        if not isinstance(mod, dict):
            continue
        name = mod.get("name") or mod.get("uid")
        mtype = str(mod.get("type") or "").lower()
        data = mod.get("data")
        if isinstance(data, str):
            modules[name] = {"type": mtype or "richtext"}
            continue
        if not isinstance(data, list):
            modules[name] = {"type": mtype or "unknown"}
            continue
        if mtype == "table":
            columns: Dict[str, str] = {}
            for col in data:
                if isinstance(col, dict) and col.get("name"):
                    columns[col["name"]] = str(col.get("type") or "text")
            modules[name] = {"type": "table", "columns": columns}
            continue
        fields: Dict[str, Any] = {}
        for f in data:
            if not isinstance(f, dict) or not f.get("name"):
                continue
            ftype = str(f.get("type") or "text").lower()
            entry: Dict[str, Any] = {"type": ftype,
                                     "required": bool(f.get("required"))}
            if ftype in ("cascader", "select", "radio", "checkbox"):
                entry["options"] = flatten_options(f.get("options"))
            fields[f["name"]] = entry
        modules[name] = {"type": mtype or "form", "fields": fields}
    return {
        "_meta": {
            "eln": eln,
            "template": template,
            "source_uid": uid,
            "record_id": item.get("id"),
            "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
        },
        "modules": modules,
    }


def print_summary(schema: Dict[str, Any]) -> None:
    meta = schema["_meta"]
    print(f"[schema] 模板 {meta['template']}（记录本 {meta['eln']}，来源记录 {meta['source_uid']}）")
    for name, mdef in schema["modules"].items():
        if mdef["type"] == "form":
            cascaders = {f: d["options"] for f, d in mdef["fields"].items() if d.get("options")}
            print(f"  [form]   {name}: {len(mdef['fields'])} 字段"
                  + (f"，下拉 {list(cascaders)}" if cascaders else ""))
            for f, opts in cascaders.items():
                print(f"           {f}: {' / '.join(opts)}")
        elif mdef["type"] == "table":
            print(f"  [table]  {name}: 列 {' | '.join(mdef['columns'])}")
        else:
            print(f"  [{mdef['type']}] {name}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="抓取 MatElab 模板 schema")
    parser.add_argument("--config", required=True, help="matelab.yaml")
    parser.add_argument("--uid", required=True,
                        help="同模板的任意一条已有记录的 UID")
    parser.add_argument("--eln", help="记录本名（默认取 config.eln_name）")
    parser.add_argument("--template", help="模板名标签（默认取 config.template_name）")
    parser.add_argument("--out", help="输出路径（默认 <项目根>/.matelab/template_schema.json）")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    eln = args.eln or cfg.get("eln_name")
    template = args.template or cfg.get("template_name")
    if not eln:
        print("[fetch] 未指定 --eln，config 里也没有 eln_name", file=sys.stderr)
        return 2

    client = MatElabClient(cfg)
    try:
        dataset = client.export_records(eln, [args.uid])
    except MatElabError as exc:
        print("[fetch] 导出失败：\n" + exc.describe(), file=sys.stderr)
        return 1
    if not dataset:
        print(f"[fetch] 记录本 {eln!r} 下找不到 uid={args.uid} 的记录", file=sys.stderr)
        return 1

    schema = extract_schema(dataset[0], eln=eln, template=template or "?", uid=args.uid)
    if not schema["modules"]:
        print("[fetch] 导出记录里没有模块数据，确认该记录属于目标模板", file=sys.stderr)
        return 1

    out = Path(args.out) if args.out else Path(cfg["_root"]) / ".matelab" / "template_schema.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(schema, ensure_ascii=False, indent=1), encoding="utf-8")
    print_summary(schema)
    print(f"[fetch] 已写入 {out}")
    print("[fetch] build_record.py / upload_record.py 会自动读取该文件做上传前校验")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""按业务事件逐笔比较两份标准化 CSV，仅输出计数和差异位置。"""

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

FIELDS = ("unit", "amount_minor", "status")
COLUMNS = ("event_id", *FIELDS)


@dataclass(frozen=True)
class Row:
    line: int
    unit: str
    amount_minor: int
    status: str


def read_rows(path: Path, side: str) -> dict[str, list[Row]]:
    groups: dict[str, list[Row]] = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if sorted(header) != sorted(COLUMNS):
            raise ValueError(f"{side}表头须恰好包含 {', '.join(COLUMNS)}")
        for values in reader:
            line = reader.line_num
            if len(values) != len(COLUMNS) or any(not v or v != v.strip() for v in values):
                raise ValueError(f"{side}第 {line} 行有空值、首尾空白或列数不符")
            data = dict(zip(header, values, strict=True))
            if not re.fullmatch(r"-?[0-9]+", data["amount_minor"]):
                raise ValueError(f"{side}第 {line} 行的 amount_minor 应为整数")
            try:
                amount = int(data["amount_minor"])
            except ValueError:
                raise ValueError(f"{side}第 {line} 行的整数过长") from None
            row = Row(line, data["unit"], amount, data["status"])
            groups.setdefault(data["event_id"], []).append(row)
    return groups


def compare(left: dict[str, list[Row]], right: dict[str, list[Row]]) -> dict:
    if not left and not right:
        raise ValueError("两侧都没有数据行，无法确认是否有可比记录")
    counts = dict.fromkeys(("matched", "duplicate", "left_only", "right_only", "mismatch"), 0)
    differences = []
    # 按输入顺序输出，保留重复事件的全部行号，不隐式取首行或末行。
    for key in chain(left, (key for key in right if key not in left)):
        a, b = left.get(key, []), right.get(key, [])
        fields = []
        if len(a) > 1 or len(b) > 1:
            kind = "duplicate"
        elif not b:
            kind = "left_only"
        elif not a:
            kind = "right_only"
        else:
            fields = [field for field in FIELDS if getattr(a[0], field) != getattr(b[0], field)]
            kind = "mismatch" if fields else "matched"
        counts[kind] += 1
        if kind != "matched":
            differences.append(
                {
                    "kind": kind,
                    "left_lines": [row.line for row in a],
                    "right_lines": [row.line for row in b],
                    "fields": fields,
                }
            )
    return {
        "left_rows": sum(map(len, left.values())),
        "right_rows": sum(map(len, right.values())),
        "keys": counts,
        "differences": differences,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    args = parser.parse_args()
    try:
        report = compare(read_rows(args.left, "左侧"), read_rows(args.right, "右侧"))
    except (OSError, csv.Error, UnicodeError):
        print("无法读取输入，请核对路径、访问权限和 UTF-8 CSV 格式", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["differences"] else 0


if __name__ == "__main__":
    sys.exit(main())

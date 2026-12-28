"""在临时目录中验证逐笔对账结果、错误处理和只读行为。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/data-reconciliation/scripts/reconcile.py"
HEADER = "event_id,unit,amount_minor,status\n"


class ReconcileTests(unittest.TestCase):
    def run_case(self, left: str, right: str, code: int) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            files = {"left.csv": left, "right.csv": right}
            for name, content in files.items():
                (folder / name).write_text(content, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), *files], cwd=folder, capture_output=True, text=True, timeout=10
            )
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("private-event", result.stdout + result.stderr)
            self.assertEqual({p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()}, files)
            if code == 2:
                self.assertFalse(result.stdout)
                self.assertTrue(result.stderr)
                return {}
            self.assertFalse(result.stderr)
            return json.loads(result.stdout)

    def test_order_bom_precision_and_negative(self) -> None:
        left = HEADER + "01,POINT,9007199254740993,posted\n1,POINT,-20,posted\n"
        right = "\ufeffstatus,unit,event_id,amount_minor\nposted,POINT,1,-20\nposted,POINT,01,9007199254740993\n"
        report = self.run_case(left, right, 0)
        self.assertEqual(report["keys"]["matched"], 2)
        self.assertEqual(report["differences"], [])

    def test_equal_totals_do_not_hide_differences(self) -> None:
        left = HEADER + "A,POINT,100,posted\nB,POINT,-20,posted\n"
        right = HEADER + "A,POINT,90,posted\nB,POINT,-10,posted\n"
        report = self.run_case(left, right, 1)
        self.assertEqual(report["keys"]["mismatch"], 2)
        self.assertEqual([d["fields"] for d in report["differences"]], [["amount_minor"], ["amount_minor"]])

    def test_duplicate_precedes_pairing(self) -> None:
        row = "private-event,POINT,1,posted\n"
        report = self.run_case(HEADER + row * 2, HEADER + row, 1)
        self.assertEqual((report["left_rows"], report["right_rows"]), (2, 1))
        self.assertEqual(report["keys"]["duplicate"], 1)
        self.assertEqual(
            report["differences"], [{"kind": "duplicate", "left_lines": [2, 3], "right_lines": [2], "fields": []}]
        )

    def test_missing_and_different_fields(self) -> None:
        left = HEADER + "X,POINT,20,pending\nprivate-event,POINT,30,pending\n"
        right = HEADER + "Y,POINT,20,pending\nprivate-event,CREDIT,30,posted\n"
        report = self.run_case(left, right, 1)
        self.assertEqual(report["keys"], dict(matched=0, left_only=1, right_only=1, mismatch=1, duplicate=0))
        self.assertEqual(report["differences"][1]["fields"], ["unit", "status"])

    def test_one_side_empty_and_quoted_fields(self) -> None:
        result = self.run_case(HEADER, HEADER + '"a,b",POINT,0,posted\n', 1)
        self.assertEqual(result["keys"]["right_only"], 1)

    def test_input_order_is_independent_of_difference_classification(self) -> None:
        left = HEADER + "A,POINT,1,posted\nB,POINT,2,posted\nC,POINT,3,posted\nC,POINT,4,posted\n"
        right = HEADER + "D,POINT,5,posted\nA,POINT,6,posted\nE,POINT,7,posted\nE,POINT,8,posted\n"
        differences = self.run_case(left, right, 1)["differences"]
        self.assertEqual(
            [(d["kind"], d["left_lines"], d["right_lines"]) for d in differences],
            [
                ("mismatch", [2], [3]),
                ("left_only", [3], []),
                ("duplicate", [4, 5], []),
                ("right_only", [], [2]),
                ("duplicate", [], [4, 5]),
            ],
        )

    def test_reject_ambiguous_input(self) -> None:
        for value in (
            "",
            HEADER,
            HEADER.replace("unit", "status"),
            HEADER + "private-event,POINT,1.20,posted\n",
            HEADER + "private-event,POINT,1,posted,unused\n",
            HEADER + "private-event,POINT,2\n",
            HEADER + "private-event,POINT,2,\n",
            HEADER + " private-event,POINT,2,posted\n",
            HEADER + '"private-event,POINT,2,posted',
        ):
            with self.subTest(value=value):
                self.run_case(value, HEADER, 2)

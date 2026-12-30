"""供 PR 和正式构建复用的本地检查。所有写入均限于临时测试环境。"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def main():
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root))
    with tempfile.TemporaryDirectory(prefix="skills-tests-") as home:
        os.environ.update(CODEX_HOME=home, GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
        subprocess.run([sys.executable, "-I", "-B", "skills/skill-release-check/scripts/check_skills.py",
                        "skills", "--index", "README.md", "--require-ui"], check=True)
        for folder in ("tests", "console/tests", ".github/actions/s3-artifact"):
            suite = unittest.TestLoader().discover(folder)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            if result.testsRun <= len(result.skipped) or not result.wasSuccessful():
                raise SystemExit(f"{folder} 检查失败或未执行测试")
        subprocess.run(["node", "--test", "console/tests/test_frontend.mjs"], check=True)


if __name__ == "__main__":
    main()

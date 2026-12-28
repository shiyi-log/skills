"""只读检查可独立分发的技能目录和可选的仓库索引。"""

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt


class DistributionMarkdown(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        # 默认解析器把 file: 链接当作文本，检查器仍需报告这种本机依赖。
        if url.lower().startswith("file:"):
            raise ValueError("本地文件链接应使用相对路径，不能使用 file: URL")
        return super().validateLink(url)


MARKDOWN = DistributionMarkdown("commonmark").enable("table")


class UniqueKeyLoader(yaml.SafeLoader):
    """避免同名字段被末项悄悄覆盖。"""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen = set()
        for key, _ in node.value:
            if key.tag == "tag:yaml.org,2002:merge":
                continue
            if not isinstance(key, yaml.ScalarNode):
                raise ValueError("YAML 字段名应为标量")
            if key.value in seen:
                raise ValueError(f"YAML 第 {key.start_mark.line + 1} 行出现重复字段")
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def load_mapping(text: str) -> dict:
    """只解析普通 YAML 数据，错误消息不输出原始配置内容。"""
    try:
        data = yaml.load(text, Loader=UniqueKeyLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        position = f"第 {mark.line + 1} 行" if mark else ""
        raise ValueError(f"YAML {position} 无法解析") from None
    if not isinstance(data, dict):
        raise ValueError("YAML 顶层应为映射")
    return data


def read_entry(folder: Path) -> str:
    entry = folder / "SKILL.md"
    if not entry.is_file():
        raise ValueError("缺少 SKILL.md")
    text = entry.read_text(encoding="utf-8")
    match = re.match(r"\A---\n(.*?)\n---(?:\n|$)", text, re.DOTALL)
    if not match:
        raise ValueError("SKILL.md 缺少完整的 YAML 文件头")
    data = load_mapping("\n" + match[1])
    name = folder.name
    if data.get("name") != name or len(name) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("name 必须与目录名一致，使用小写字母、数字和单个连字符，最长 64 个字符")
    desc = data.get("description")
    if not isinstance(desc, str) or not desc.strip() or len(desc) > 1024 or re.search(r"[<>]", desc):
        raise ValueError("description 应为非空文本，最多 1024 个字符且不含尖括号")
    if desc.strip().startswith("[TODO:"):
        raise ValueError("description 仍是初始化模板的占位文本")
    body = text[match.end() :]
    if not body.strip():
        raise ValueError("SKILL.md 缺少说明正文")
    # 用空行保留原始行号，避免把文件头中的示例当成正文链接。
    return "\n" * text[: match.end()].count("\n") + body


def check_ui(folder: Path, required: bool) -> None:
    path = folder / "agents/openai.yaml"
    if not required and not path.exists():
        return
    if not path.is_file():
        raise ValueError("缺少 agents/openai.yaml")
    interface = load_mapping(path.read_text(encoding="utf-8")).get("interface", {})
    if not isinstance(interface, dict):
        raise ValueError("agents/openai.yaml 的 interface 应为映射")
    for key in ("display_name", "short_description", "default_prompt"):
        if required or key in interface:
            value = interface.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"agents/openai.yaml 缺少有效的 {key}")
    prompt = interface.get("default_prompt")
    if prompt and not re.search(rf"\${re.escape(folder.name)}(?![a-zA-Z0-9_-])", prompt):
        raise ValueError(f"default_prompt 应包含 ${folder.name}")
    for key in ("icon_small", "icon_large"):
        if key not in interface:
            continue
        value = interface[key]
        if not isinstance(value, str) or Path(value).is_absolute():
            raise ValueError(f"{key} 应为相对路径")
        icon = (folder / value).resolve()
        if not icon.is_relative_to(folder) or not icon.is_file():
            raise ValueError(f"{key} 引用的图标缺失或超出技能目录")


def check_links(path: Path, text: str, root: Path) -> set[Path]:
    """使用 Markdown 解析器跳过代码块，按源文件位置解析本地链接。"""
    targets = set()
    for token in MARKDOWN.parse(text):
        if (
            path.name == "SKILL.md"
            and token.type == "inline"
            and re.fullmatch(r"\[TODO:[^\n]*\]", token.content.strip())
        ):
            raise ValueError("SKILL.md 正文仍含初始化模板的占位段落")
        for child in token.children or []:
            if child.type not in ("link_open", "image"):
                continue
            url = urlsplit(child.attrGet("href" if child.type == "link_open" else "src") or "")
            local_path = unquote(url.path)
            # 盘符会被 urlsplit 识别为单字符协议。即使当前文件存在，绝对路径也无法随包迁移。
            if (not url.scheme or len(url.scheme) == 1) and local_path.startswith(("/", "\\")) and not url.netloc:
                line = token.map[0] + 1 if token.map else "?"
                raise ValueError(f"{path.relative_to(root)} 第 {line} 行附近的本地链接应使用相对路径")
            if url.scheme or url.netloc or not local_path:
                continue
            dest = (path.parent / local_path).resolve()
            if not dest.is_relative_to(root) or not dest.exists():
                line = token.map[0] + 1 if token.map else "?"
                raise ValueError(f"{path.relative_to(root)} 第 {line} 行附近的链接缺失或超出分发目录")
            if child.type == "link_open":
                targets.add(dest)
    return targets


def check_folder(folder: Path, require_ui: bool) -> None:
    if folder.is_symlink() or any(item.is_symlink() for item in folder.rglob("*")):
        raise ValueError("独立分发检查不接受符号链接")
    if not folder.is_dir():
        raise ValueError("技能路径应为目录")
    entry = folder / "SKILL.md"
    body = read_entry(folder)
    check_ui(folder, require_ui)
    for doc in folder.rglob("*.md"):
        text = body if doc == entry else doc.read_text(encoding="utf-8")
        check_links(doc, text, folder)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="单个技能或技能集合目录")
    parser.add_argument("--index", type=Path, help="要求逐项链接到 SKILL.md 的 Markdown 索引")
    parser.add_argument("--require-ui", action="store_true", help="要求提供完整界面字段")
    args = parser.parse_args()
    root = args.path.absolute()
    if root.is_symlink() or not root.is_dir():
        parser.error("需要一个实际存在的目录，不能是符号链接")
    root = root.resolve()
    folders = (
        [root]
        if (root / "SKILL.md").is_file()
        else sorted(p for p in root.iterdir() if not p.name.startswith(".") and (p.is_dir() or p.is_symlink()))
    )
    if not folders:
        parser.error("未找到技能目录")
    failed = 0
    for folder in folders:
        try:
            check_folder(folder, args.require_ui)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"{folder.name} 检查失败，{exc}", file=sys.stderr)
            failed += 1
    if args.index:
        try:
            index = args.index.resolve()
            targets = check_links(index, index.read_text(encoding="utf-8"), index.parent)
            missing = [f.name for f in folders if f / "SKILL.md" not in targets]
            if missing:
                raise ValueError("未链接入口 " + "、".join(missing))
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"索引检查失败，{exc}", file=sys.stderr)
            failed += 1
    print(f"已检查 {len(folders)} 个技能，失败项 {failed} 个")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

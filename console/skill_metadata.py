"""按 Codex 技能文件头的规则读取 YAML 标量。"""

import yaml


class _FrontmatterLoader(yaml.SafeLoader):
    # 名称 on、off、001 等应保留原文。未加引号的空值仍表示缺省。
    # 独立构造解析表，不改变其他 YAML 文件的 SafeLoader 行为。
    yaml_implicit_resolvers = {
        first: [rule for rule in rules if rule[0] in ("tag:yaml.org,2002:null", "tag:yaml.org,2002:merge")]
        for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


def load_frontmatter(raw: str | bytes) -> dict:
    """读取已去掉两行分隔符的文件头，仅接受映射。"""
    value = yaml.load(raw, Loader=_FrontmatterLoader)
    if not isinstance(value, dict):
        raise yaml.YAMLError("技能文件头必须是映射。")
    return value

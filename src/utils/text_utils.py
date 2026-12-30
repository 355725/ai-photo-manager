"""文本小工具：话题标签等模型输出/用户输入的健壮化处理。"""

__all__ = ["clean_tags"]


def clean_tags(tags) -> list:
    """把任意形态的话题标签规整成「去重、去 # 与空白、非空」的字符串列表。

    容忍以下真实脏数据：
    - 整体是个字符串（**不能被按字符拆开**，如 "旅行" 不应变成 ["旅","行"]）；
    - bytes / 数字 / None 混在列表里；
    - 标签自带 '# 前缀、前后有空白（如 "  # 旅行 "）；
    - 纯 "#" 或空白构成的空标签；
    - 重复标签。
    """
    if tags is None:
        return []
    if isinstance(tags, (str, bytes)):
        tags = [tags]
    else:
        try:
            tags = list(tags)
        except TypeError:
            tags = [tags]

    out, seen = [], set()
    for t in tags:
        if t is None:
            continue
        if isinstance(t, bytes):
            try:
                t = t.decode("utf-8", errors="ignore")
            except Exception:
                continue
        s = str(t).strip().lstrip("#").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out

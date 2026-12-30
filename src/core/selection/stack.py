"""照片堆叠（仿 Lightroom 的 AgLibraryCollectionStack）。

同一组连拍/相似照片折叠成一叠：只露封面（组内最优的一张），角标显示张数。
上万张连拍铺满屏幕时，堆叠是唯一能看清全貌的方式。

基于 `selection.grouping` 的分组结果，本模块只负责「叠」的数据组织，
展开/折叠状态由界面持有。
"""
from typing import Dict, Iterable, List, Optional, Set

from src.core.selection.grouping import group_rank, group_records


def build_stacks(records: Iterable, time_gap: float = 2.0,
                 phash_dist: int = 8) -> List[Dict]:
    """返回 [{cover, members}]，封面为组内最优；堆叠之间按封面优劣排序。"""
    stacks: List[Dict] = []
    for g in group_records(list(records), time_gap=time_gap, phash_dist=phash_dist):
        members = sorted(g, key=group_rank, reverse=True)
        stacks.append({"cover": members[0], "members": members})
    stacks.sort(key=lambda s: group_rank(s["cover"]), reverse=True)
    return stacks


def flatten(stacks: Iterable[Dict], expanded: Optional[Set[str]] = None) -> List:
    """按展开状态铺平：折叠的叠只出封面，展开的叠出全部成员。"""
    out: List = []
    for s in stacks:
        if expanded and s["cover"].path in expanded:
            out.extend(s["members"])
        else:
            out.append(s["cover"])
    return out


def stack_count(stack: Dict) -> int:
    return len(stack.get("members") or [])

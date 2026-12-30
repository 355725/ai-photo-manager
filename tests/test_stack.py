"""照片堆叠单测：封面取组内最优、折叠只出封面、展开出全部。"""
import os
import shutil
import tempfile

import pytest

from src.core.image_io import ImageMeta
from src.core.record import PhotoRecord
from src.core.selection.stack import build_stacks, flatten


def _rec(tmpdir, name, dt_taken, score):
    p = os.path.join(tmpdir, name)
    open(p, "wb").write(b"\xff\xd8\xff\xe0")
    r = PhotoRecord(path=p)
    r.meta = ImageMeta(path=p, exif={"datetime_taken": dt_taken})
    r.total_score = score
    return r


@pytest.fixture
def tmp():
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_cover_is_best_of_group(tmp):
    recs = [_rec(tmp, "a.jpg", "2026:01:01 10:00:00", 60),
            _rec(tmp, "b.jpg", "2026:01:01 10:00:00", 95),
            _rec(tmp, "c.jpg", "2026:01:01 10:00:00", 75)]
    stacks = build_stacks(recs)
    assert len(stacks) == 1
    assert stacks[0]["cover"].name == "b.jpg"
    assert len(stacks[0]["members"]) == 3


def test_collapsed_shows_only_covers(tmp):
    recs = [_rec(tmp, "a.jpg", "2026:01:01 10:00:00", 90),
            _rec(tmp, "b.jpg", "2026:01:01 10:00:00", 80),
            _rec(tmp, "c.jpg", "2026:01:01 11:00:00", 70)]
    stacks = build_stacks(recs)
    assert [r.name for r in flatten(stacks)] == ["a.jpg", "c.jpg"]


def test_expanded_shows_all(tmp):
    recs = [_rec(tmp, "a.jpg", "2026:01:01 10:00:00", 90),
            _rec(tmp, "b.jpg", "2026:01:01 10:00:00", 80),
            _rec(tmp, "c.jpg", "2026:01:01 11:00:00", 70)]
    stacks = build_stacks(recs)
    out = flatten(stacks, expanded={stacks[0]["cover"].path})
    assert sorted(r.name for r in out) == ["a.jpg", "b.jpg", "c.jpg"]


def test_stack_order_by_cover(tmp):
    recs = [_rec(tmp, "low.jpg", "2026:01:01 10:00:00", 40),
            _rec(tmp, "high.jpg", "2026:01:01 11:00:00", 99)]
    stacks = build_stacks(recs)
    assert [s["cover"].name for s in stacks] == ["high.jpg", "low.jpg"]

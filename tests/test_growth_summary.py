"""摄影成长复盘：只聚合本地历史，不额外调用 AI。"""
from types import SimpleNamespace

from src.core.growth_summary import score_snapshot, summarize_growth


def _scores(value, **overrides):
    base = {
        "composition": value, "lighting": value, "color": value,
        "sharpness": value, "subject": value, "emotion": value,
        "story": value, "publish_value": value,
    }
    base.update(overrides)
    return base


def test_score_snapshot_averages_scored_records():
    records = [
        SimpleNamespace(ai={"scores": _scores(80, composition=90)}),
        SimpleNamespace(ai={"scores": _scores(70, composition=80)}),
        SimpleNamespace(ai={}),
    ]
    snapshot = score_snapshot(records)
    assert snapshot["scored"] == 2
    assert snapshot["score_averages"]["composition"] == 85.0
    assert snapshot["score_averages"]["lighting"] == 75.0
    assert snapshot["average_score"] == 76.2


def test_growth_summary_uses_weighted_history_and_returns_practice_tip():
    entries = [
        {"scored": 10, "score_averages": _scores(80, composition=90, story=60)},
        {"scored": 2, "score_averages": _scores(70, composition=80, story=50)},
        {"scored": 5},  # 旧版历史无评分快照，应忽略
    ]
    growth = summarize_growth(entries)
    assert growth["reports"] == 2
    assert growth["scored"] == 12
    assert growth["strengths"][0]["key"] == "composition"
    assert growth["focus"][0]["key"] == "story"
    assert growth["focus"][0]["tip"]


def test_growth_summary_handles_old_history_without_scores():
    growth = summarize_growth([{"time": "2026-01-01", "picked": 3}])
    assert growth == {
        "reports": 0,
        "scored": 0,
        "overall": 0.0,
        "strengths": [],
        "focus": [],
    }


def test_settings_persists_growth_snapshot(tmp_path):
    """批量报告历史必须持久化评分快照，后续打开应用才能做本地复盘。"""
    from PySide6.QtCore import QSettings
    from src.config.settings import SettingsManager

    settings = SettingsManager()
    settings._qs = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    settings._qs.clear()
    snapshot = {"scored": 2, "score_averages": _scores(80), "average_score": 80.0}
    settings.add_recent_report("photos", "report.html", total=2, picked=1, **snapshot)

    entry = settings.get_recent_reports()[0]
    assert entry["scored"] == 2
    assert entry["score_averages"]["composition"] == 80
    assert entry["average_score"] == 80.0

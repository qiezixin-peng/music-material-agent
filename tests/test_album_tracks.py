from pathlib import Path

from music_material_agent.adapters.go_music_dl_adapter import GoMusicDlAdapter
from music_material_agent.url_collection import collect_album_tracks


def test_collect_album_tracks_validates_reported_count(monkeypatch, tmp_path: Path) -> None:
    captured = {}
    def run(self, request, timeout):
        captured.update(request)
        return {
        "status": "OK", "album_metadata": {"track_count": 2, "play_count": 0},
        "tracks": [{"id": "1", "duration": 0, "extra": {"lang_codes": '["YUE"]', "song_maker_team": '{"composers":[{"name":"A"}]}', "collect_count": "0"} }],
        }
    monkeypatch.setattr(GoMusicDlAdapter, "_run_soda_helper", run)
    result = collect_album_tracks("soda", "9", tmp_path)
    assert result["status"] == "SEARCH_PARTIAL"
    assert result["count_valid"] is False
    assert result["raw"]["album_metadata"]["play_count"] == 0
    assert result["tracks"][0]["lang_codes"] == ["YUE"]
    assert result["tracks"][0]["composer_raw"] == "A"
    assert result["tracks"][0]["collect_count"] == 0
    assert captured == {"operation": "album_metadata", "platform": "soda", "album_id": "9"}

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .adapters.entity_metadata import normalize_album_metadata
from .adapters.go_music_dl_adapter import GoMusicDlAdapter
from .metadata_quality import annotate_release_company, company_display


def song_maker_fields(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {"song_maker_team_raw": value}
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {"song_maker_team": value}
    for source, plural, single in (
        ("composers", "composers_raw", "composer_raw"),
        ("lyricists", "lyricists_raw", "lyricist_raw"),
    ):
        names: list[str] = []
        for item in value.get(source) or []:
            name = item.get("name") if isinstance(item, dict) else item
            name = str(name or "").strip()
            if name and name not in names:
                names.append(name)
        if names:
            result[plural] = names
            result[single] = " / ".join(names)
            result[single.replace("_raw", "_display")] = " / ".join(
                company_display(name) or name for name in names
            )
    return result


def collect_album_tracks(platform: str, album_id: str, trace_dir: str | Path) -> dict[str, Any]:
    """Return native album tracks with normalized fields and count validation."""
    platform = str(platform).strip().casefold()
    album_id = str(album_id).strip()
    if not platform or not album_id:
        raise ValueError("platform and album_id are required")
    trace = Path(trace_dir).resolve()
    trace.mkdir(parents=True, exist_ok=True)
    raw = GoMusicDlAdapter(trace)._run_soda_helper(
        {"operation": "album_metadata", "platform": platform, "album_id": album_id}, timeout=60
    )
    tracks = raw.get("tracks")
    metadata = raw.get("album_metadata")
    if raw.get("status") != "OK" or not isinstance(tracks, list) or not isinstance(metadata, dict):
        return {
            "status": str(raw.get("status") or "ALBUM_METADATA_UNAVAILABLE"),
            "raw": raw,
            "tracks": [],
            "count_valid": False,
        }
    try:
        expected = int(metadata.get("track_count"))
    except (TypeError, ValueError):
        expected = None
    normalized_tracks: list[dict[str, Any]] = []
    for raw_track in tracks:
        if not isinstance(raw_track, dict):
            continue
        track = dict(raw_track)
        extra = dict(track.get("extra") or {}) if isinstance(track.get("extra"), dict) else {}
        for key in ("collect_count", "comment_count", "share_count", "vocal"):
            if key in extra:
                try:
                    track[key] = int(extra[key])
                except (TypeError, ValueError):
                    pass
        if extra.get("lang_codes"):
            try:
                track["lang_codes"] = json.loads(extra["lang_codes"])
            except (json.JSONDecodeError, TypeError):
                track["lang_codes"] = [extra["lang_codes"]]
        track.update(song_maker_fields(extra.get("song_maker_team")))
        normalized_tracks.append(track)
    count_valid = expected is None or expected == len(normalized_tracks)
    display_metadata = normalize_album_metadata(platform, album_id, metadata)
    annotate_release_company(display_metadata)
    return {
        "status": "OK" if count_valid else "SEARCH_PARTIAL",
        "platform": platform,
        "album_id": album_id,
        "tracks": normalized_tracks,
        "track_count": expected,
        "count_valid": count_valid,
        "display_metadata": display_metadata,
        "raw": raw,
    }

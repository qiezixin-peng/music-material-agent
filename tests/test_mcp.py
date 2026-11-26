from __future__ import annotations

import pytest
import json
import subprocess

from music_material_agent.mcp_server import mcp


@pytest.mark.anyio
async def test_mcp_registers_durable_workflow_tools() -> None:
    tools = {tool.name for tool in await mcp.list_tools()}
    assert {
        "inspect_workbook",
        "expand_search_queries",
        "rank_track_candidates",
        "classify_search_result",
        "get_search_capabilities",
        "search_track_everywhere",
        "collect_music_url",
        "collect_album_tracks",
        "collect_music_urls_batch",
        "verify_upc_catalog",
        "create_job",
        "claim_platform_partition",
        "record_platform_observation",
        "seal_platform_partition",
        "create_review_plan",
        "submit_review_verdict",
        "get_review_coverage",
        "collect_platform_batch",
        "collect_materials_batch",
        "review_platform_batch",
        "finalize_job",
    } <= tools


@pytest.mark.anyio
async def test_album_tracks_go_json_to_mcp_contract(monkeypatch, tmp_path) -> None:
    from music_material_agent.adapters import go_music_dl_adapter
    from music_material_agent import mcp_server

    helper = tmp_path / "soda-helper.exe"
    helper.write_bytes(b"offline fixture")
    monkeypatch.setattr(go_music_dl_adapter, "DEFAULT_SODA_HELPER", helper)
    monkeypatch.setattr(go_music_dl_adapter, "read_soda_client_cookie", lambda: ("", 0))
    payload = {
        "status": "OK",
        "album_metadata": {"platform": "soda", "album_id": "9", "album_name": "Album", "track_count": 1},
        "tracks": [{"id": "1", "name": "Track", "artists": "Artist", "album": "Album", "album_id": "9", "duration": 12, "cover": "", "extra": {"collect_count": "0"}}],
    }
    monkeypatch.setattr(
        go_music_dl_adapter.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, json.dumps(payload).encode(), b""),
    )
    monkeypatch.setattr(mcp_server, "_new_search_runtime", lambda: tmp_path / "runtime")
    returned = await mcp.call_tool("collect_album_tracks", {"platform": "soda", "album_id": "9"})
    structured = returned.structured_content
    assert structured["status"] == "OK"
    assert structured["count_valid"] is True
    assert structured["tracks"][0]["collect_count"] == 0
    assert structured["raw"]["tracks"][0]["id"] == "1"

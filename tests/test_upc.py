import httpx
import pytest

from music_material_agent.upc import validate_gtin, verify_upc_catalog


def test_validate_gtin_rejects_bad_check_digit() -> None:
    with pytest.raises(ValueError):
        validate_gtin("012345678906")


def test_verify_upc_catalog_matches_expected_track() -> None:
    payload = {
        "resultCount": 1,
        "results": [
            {
                "wrapperType": "track",
                "kind": "song",
                "trackId": 7,
                "trackName": "Example Song",
                "artistName": "Example Artist",
                "collectionName": "Example Album",
            }
        ],
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload, request=request))
    result = verify_upc_catalog(
        "012345678905",
        expected_title="Example Song",
        expected_artist="Example Artist",
        client_factory=lambda **kwargs: httpx.Client(transport=transport, **kwargs),
    )
    assert result["status"] == "MATCH"
    assert result["catalog_evidence_only"] is True

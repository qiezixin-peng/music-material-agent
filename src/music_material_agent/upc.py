from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable

import httpx


def validate_gtin(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) not in {8, 12, 13, 14}:
        raise ValueError("UPC/GTIN must contain 8, 12, 13, or 14 digits")
    total = 0
    for offset, digit in enumerate(reversed(digits[:-1]), start=1):
        total += int(digit) * (3 if offset % 2 else 1)
    expected = (10 - total % 10) % 10
    if expected != int(digits[-1]):
        raise ValueError("UPC/GTIN check digit is invalid")
    return digits


def _normalized(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(character for character in text if character.isalnum())


def verify_upc_catalog(
    upc: str,
    *,
    expected_title: str | None = None,
    expected_artist: str | None = None,
    country: str = "US",
    client_factory: Callable[..., httpx.Client] = httpx.Client,
) -> dict[str, Any]:
    """Use Apple's public catalog as corroborating evidence, never as sole UPC truth."""
    digits = validate_gtin(upc)
    with client_factory(timeout=20, follow_redirects=True) as client:
        response = client.get(
            "https://itunes.apple.com/lookup",
            params={"upc": digits, "entity": "song", "country": str(country or "US").upper()},
            headers={"User-Agent": "MusicMaterialAgent/0.1 (+catalog verification)"},
        )
        response.raise_for_status()
    payload = response.json()
    tracks: list[dict[str, Any]] = []
    collection: dict[str, Any] | None = None
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        if item.get("wrapperType") == "collection":
            collection = {
                "collection_id": item.get("collectionId"),
                "collection_name": item.get("collectionName"),
                "artist_name": item.get("artistName"),
                "release_date": item.get("releaseDate"),
                "track_count": item.get("trackCount"),
                "country": item.get("country"),
            }
        elif item.get("wrapperType") == "track" or item.get("kind") == "song":
            tracks.append(
                {
                    "track_id": item.get("trackId"),
                    "track_name": item.get("trackName"),
                    "artist_name": item.get("artistName"),
                    "collection_name": item.get("collectionName"),
                    "release_date": item.get("releaseDate"),
                    "duration_ms": item.get("trackTimeMillis"),
                    "track_number": item.get("trackNumber"),
                }
            )
    title_key = _normalized(expected_title)
    artist_key = _normalized(expected_artist)
    matches = [
        item
        for item in tracks
        if (not title_key or _normalized(item.get("track_name")) == title_key)
        and (not artist_key or artist_key in _normalized(item.get("artist_name")))
    ]
    if not tracks and collection is None:
        status = "NOT_FOUND_IN_APPLE_CATALOG"
    elif expected_title or expected_artist:
        status = "MATCH" if matches else "MISMATCH"
    else:
        status = "FOUND_UNCOMPARED"
    return {
        "status": status,
        "upc": digits,
        "source": "apple.itunes.lookup.upc",
        "catalog_evidence_only": True,
        "absence_is_not_invalidity_proof": True,
        "collection": collection,
        "tracks": tracks,
        "matched_tracks": matches,
    }

package soda

import (
	"encoding/json"
	"testing"
)

func TestSodaTrackJSONMapsNativeFieldsAndZeroStats(t *testing.T) {
	raw := []byte(`{"id":"42","name":"track","lang_codes":["YUE"],"song_maker_team":{"composers":[{"name":"A"}]},"vocal":0,"stats":{"count_collected":0,"count_comments":0,"count_shared":0}}`)
	var track sodaTrack
	if err := json.Unmarshal(raw, &track); err != nil {
		t.Fatal(err)
	}
	extra := sodaTrackNativeExtra(track, map[string]string{})
	for _, key := range []string{"lang_codes", "song_maker_team", "vocal", "collect_count", "comment_count", "share_count"} {
		if _, ok := extra[key]; !ok {
			t.Fatalf("missing mapped field %q in %#v", key, extra)
		}
	}
	if extra["collect_count"] != "0" || extra["comment_count"] != "0" || extra["share_count"] != "0" || extra["vocal"] != "0" {
		t.Fatalf("zero values were not preserved: %#v", extra)
	}
}

func TestParseSodaShareAlbumPagePreservesCompanyAndPCLines(t *testing.T) {
	raw := []byte(`<html><script>_ROUTER_DATA = {"loaderData":{"album_page":{"albumInfo":{"id":"123","name":"Album","company":"抖音音乐","pclines":["© ℗ 示例公司"],"intro":"第一行简介\n第二行简介","count_tracks":1},"trackList":[{"id":"1","name":"Track","vocal":1}]}}};</script></html>`)
	page, err := parseSodaShareAlbumPage(raw)
	if err != nil {
		t.Fatal(err)
	}
	info := page.LoaderData.AlbumPage.AlbumInfo
	if info.Company != "抖音音乐" {
		t.Fatalf("Company = %q, want %q", info.Company, "抖音音乐")
	}
	if len(info.PCLines) != 1 || info.PCLines[0] != "© ℗ 示例公司" {
		t.Fatalf("PCLines = %#v", info.PCLines)
	}
	if info.Intro != "第一行简介\n第二行简介" {
		t.Fatalf("Intro = %q, want %q", info.Intro, "第一行简介\n第二行简介")
	}
}

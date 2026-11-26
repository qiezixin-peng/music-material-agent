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

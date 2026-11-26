package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestNormalizeAlbumDatePreservesTwoDigitDay(t *testing.T) {
	tests := map[string]string{
		"2020-04-30":  "2020-04-30",
		"2001/06/14":  "2001-06-14",
		"2025年11月17日": "2025-11-17",
		"2000-01-07":  "2000-01-07",
	}
	for input, want := range tests {
		if got := normalizeAlbumDate(input); got != want {
			t.Fatalf("normalizeAlbumDate(%q) = %q, want %q", input, got, want)
		}
	}
}

func TestAuthorizedStagingPathRejectsEscapes(t *testing.T) {
	root := t.TempDir()
	for _, value := range []string{"../escape.part", filepath.Join(root, "absolute.part")} {
		if _, err := authorizedStagingPath(root, value); err == nil {
			t.Fatalf("authorizedStagingPath accepted %q", value)
		}
	}
	outside := t.TempDir()
	link := filepath.Join(root, "linked")
	if err := os.Symlink(outside, link); err == nil {
		if _, err := authorizedStagingPath(root, filepath.Join("linked", "escape.part")); err == nil {
			t.Fatal("authorizedStagingPath accepted a symlink escape")
		}
	}
}

func TestAuthorizedStagingPathAcceptsRelativeFile(t *testing.T) {
	root := t.TempDir()
	got, err := authorizedStagingPath(root, filepath.Join("nested", "audio.part"))
	if err != nil {
		t.Fatal(err)
	}
	if rel, err := filepath.Rel(root, got); err != nil || rel != filepath.Join("nested", "audio.part") {
		t.Fatalf("unexpected authorized path %q (%v)", got, err)
	}
}

func TestSafeErrorRedactsHeadersAndURLCredentials(t *testing.T) {
	raw := "request failed Cookie: first=one; second=two, third=three\nAuthorization: Bearer visible https://example.invalid/a?token=one&X-Amz-Signature=two"
	got := safeError(errors.New(raw))
	for _, secret := range []string{"first=one", "second=two", "third=three", "Bearer visible", "token=one", "Signature=two"} {
		if strings.Contains(got, secret) {
			t.Fatalf("safeError leaked sensitive value %q", secret)
		}
	}
}

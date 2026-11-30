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

func TestSecureRegularFileRejectsHardLinks(t *testing.T) {
	root := t.TempDir()
	original := filepath.Join(root, "original.part")
	linked := filepath.Join(root, "linked.part")
	if err := os.WriteFile(original, []byte("audio"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(original, linked); err != nil {
		t.Skipf("hard links unavailable: %v", err)
	}
	if _, err := secureRegularFile(original, 1); err == nil {
		t.Fatal("multi-link download file was accepted")
	}
}

func TestAtomicInstallDoesNotReplaceAppearingDestination(t *testing.T) {
	root := t.TempDir()
	temporary := filepath.Join(root, "random.part")
	target := filepath.Join(root, "final.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(target, []byte("attacker"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := atomicInstallDownloadedFile(root, "final.part", temporary, info); err == nil {
		t.Fatal("install replaced a destination that appeared after validation")
	}
	content, err := os.ReadFile(target)
	if err != nil || string(content) != "attacker" {
		t.Fatalf("existing destination changed: %q (%v)", content, err)
	}
}

func TestAtomicInstallFaultBeforeLinkLeavesNoDestination(t *testing.T) {
	root := t.TempDir()
	temporary := filepath.Join(root, "random.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	installFaultHook = func(stage string) error { return errors.New("injected install failure") }
	defer func() { installFaultHook = nil }()
	if _, err := atomicInstallDownloadedFile(root, "final.part", temporary, info); err == nil {
		t.Fatal("fault injection did not fail")
	}
	if _, err := os.Lstat(filepath.Join(root, "final.part")); !os.IsNotExist(err) {
		t.Fatalf("destination artifact remained: %v", err)
	}
	if content, err := os.ReadFile(temporary); err != nil || string(content) != "download" {
		t.Fatalf("temporary file was not preserved for caller cleanup: %q %v", content, err)
	}
}

func TestAtomicInstallSuccessUsesSameFileAndRemovesTemporaryName(t *testing.T) {
	root := t.TempDir()
	temporary := filepath.Join(root, "random.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	installed, err := atomicInstallDownloadedFile(root, "final.part", temporary, info)
	if err != nil {
		t.Fatal(err)
	}
	if installed.Size() != int64(len("download")) {
		t.Fatalf("unexpected size %d", installed.Size())
	}
	if _, err := os.Lstat(temporary); !os.IsNotExist(err) {
		t.Fatalf("temporary name remains: %v", err)
	}
	content, err := os.ReadFile(filepath.Join(root, "final.part"))
	if err != nil || string(content) != "download" {
		t.Fatalf("installed content: %q %v", content, err)
	}
}

func TestExtractSodaAlbumCompanyHandlesDualMarkersAndPlatformFallback(t *testing.T) {
	tests := []struct {
		name        string
		extra       map[string]string
		description string
		wantCompany string
		wantKind    string
	}{
		{
			name:        "dual markers © then ℗",
			description: "© ℗ 深圳市听见极光音乐有限公司",
			wantCompany: "深圳市听见极光音乐有限公司",
			wantKind:    "phonographic_copyright_notice",
		},
		{
			name:        "company in extra without pclines",
			extra:       map[string]string{"company": "抖音音乐"},
			description: "",
			wantCompany: "抖音音乐",
			wantKind:    "platform_company",
		},
		{
			name:        "single p marker",
			description: "℗ 深圳市丁登文化传媒有限公司",
			wantCompany: "深圳市丁登文化传媒有限公司",
			wantKind:    "phonographic_copyright_notice",
		},
		{
			name:        "single c marker",
			description: "© 华纳唱片",
			wantCompany: "华纳唱片",
			wantKind:    "copyright_notice",
		},
		{
			name:        "release date line is not treated as company",
			description: "发行时间：2025-01-01",
			wantCompany: "",
			wantKind:    "",
		},
		{
			name:        "pclines in extra takes precedence over album intro prose",
			extra:       map[string]string{"pclines": `["℗ 深圳市丁登文化传媒有限公司"]`},
			description: "小小的缺陷是你最可爱的闪光点\n真爱假说 完美恋人也没你特别",
			wantCompany: "深圳市丁登文化传媒有限公司",
			wantKind:    "phonographic_copyright_notice",
		},
		{
			name:        "plain album intro prose without copyright markers is not treated as company",
			description: "小小的缺陷是你最可爱的闪光点\n真爱假说 完美恋人也没你特别",
			wantCompany: "",
			wantKind:    "",
		},
	}
	for _, tc := range tests {
		gotCompany, gotKind := extractSodaAlbumCompany(tc.extra, tc.description)
		if gotCompany != tc.wantCompany || gotKind != tc.wantKind {
			t.Fatalf("%s: got (%q, %q), want (%q, %q)", tc.name, gotCompany, gotKind, tc.wantCompany, tc.wantKind)
		}
	}
}

func TestAtomicInstallFaultAfterLinkRollsBackDestination(t *testing.T) {
	root := t.TempDir()
	temporary := filepath.Join(root, "random.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	installFaultHook = func(stage string) error {
		if stage == "after_link" {
			return errors.New("injected post-link failure")
		}
		return nil
	}
	defer func() { installFaultHook = nil }()
	if _, err := atomicInstallDownloadedFile(root, "final.part", temporary, info); err == nil {
		t.Fatal("fault injection did not fail")
	}
	if _, err := os.Lstat(filepath.Join(root, "final.part")); !os.IsNotExist(err) {
		t.Fatalf("destination artifact remained: %v", err)
	}
}

//go:build !windows

package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func TestAtomicInstallRollbackPreservesReplacedDestination(t *testing.T) {
	root := t.TempDir()
	temporary := filepath.Join(root, "payload.part")
	target := filepath.Join(root, "final.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	installFaultHook = func(stage string) error {
		switch stage {
		case "after_link":
			return errors.New("force rollback")
		case "before_rollback_recheck":
			if err := os.Remove(target); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(target, []byte("other-owner"), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		return nil
	}
	defer func() { installFaultHook = nil }()
	if _, err := atomicInstallDownloadedFile(root, "final.part", temporary, info); err == nil {
		t.Fatal("injected rollback unexpectedly succeeded")
	}
	if got, err := os.ReadFile(target); err != nil || string(got) != "other-owner" {
		t.Fatalf("replacement destination was changed: %q %v", got, err)
	}
}

func TestAtomicInstallCleanupPreservesReplacedTemporaryName(t *testing.T) {
	root := t.TempDir()
	temporary := filepath.Join(root, "payload.part")
	target := filepath.Join(root, "final.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	installFaultHook = func(stage string) error {
		if stage == "before_temp_recheck" {
			if err := os.Remove(temporary); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(temporary, []byte("other-owner"), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		return nil
	}
	defer func() { installFaultHook = nil }()
	if _, err := atomicInstallDownloadedFile(root, "final.part", temporary, info); err == nil {
		t.Fatal("replaced temporary name unexpectedly succeeded")
	}
	if got, err := os.ReadFile(temporary); err != nil || string(got) != "other-owner" {
		t.Fatalf("replacement temporary was changed: %q %v", got, err)
	}
	if _, err := os.Lstat(target); !os.IsNotExist(err) {
		t.Fatalf("owned destination was not rolled back: %v", err)
	}
}

func TestAtomicInstallUsesOpenedParentWhenPathNameIsReplaced(t *testing.T) {
	root := t.TempDir()
	originalParent := filepath.Join(root, "nested")
	movedParent := filepath.Join(root, "original-parent")
	if err := os.Mkdir(originalParent, 0o700); err != nil {
		t.Fatal(err)
	}
	temporary := filepath.Join(root, "payload.part")
	if err := os.WriteFile(temporary, []byte("download"), 0o600); err != nil {
		t.Fatal(err)
	}
	info, err := secureRegularFile(temporary, 1)
	if err != nil {
		t.Fatal(err)
	}
	installFaultHook = func(stage string) error {
		if stage == "before_link" {
			if err := os.Rename(originalParent, movedParent); err != nil {
				t.Fatal(err)
			}
			if err := os.Mkdir(originalParent, 0o700); err != nil {
				t.Fatal(err)
			}
		}
		return nil
	}
	defer func() { installFaultHook = nil }()
	if _, err := atomicInstallDownloadedFile(root, filepath.Join("nested", "final.part"), temporary, info); err != nil {
		t.Fatal(err)
	}
	if entries, err := os.ReadDir(originalParent); err != nil || len(entries) != 0 {
		t.Fatalf("replacement parent was written: %v %v", entries, err)
	}
	if got, err := os.ReadFile(filepath.Join(movedParent, "final.part")); err != nil || string(got) != "download" {
		t.Fatalf("opened parent did not receive owned file: %q %v", got, err)
	}
}

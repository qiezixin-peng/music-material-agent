//go:build !windows

package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"

	"golang.org/x/sys/unix"
)

var installFaultHook func(string) error

func fileIsReparsePoint(_ os.FileInfo) bool { return false }

func fileLinkCount(_ *os.File, info os.FileInfo) (uint64, error) {
	value := reflect.ValueOf(info.Sys())
	if value.Kind() == reflect.Pointer {
		value = value.Elem()
	}
	field := value.FieldByName("Nlink")
	if !field.IsValid() {
		return 0, errors.New("hard-link count unavailable")
	}
	return field.Convert(reflect.TypeOf(uint64(0))).Uint(), nil
}

func openDirectoryTree(root string, relativeParent string) (int, error) {
	fd, err := unix.Open(root, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return -1, err
	}
	for _, part := range strings.Split(filepath.Clean(relativeParent), string(filepath.Separator)) {
		if part == "." || part == "" {
			continue
		}
		if part == ".." {
			unix.Close(fd)
			return -1, errors.New("parent traversal rejected")
		}
		next, openErr := unix.Openat(fd, part, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
		unix.Close(fd)
		if openErr != nil {
			return -1, openErr
		}
		fd = next
	}
	return fd, nil
}

func sameUnixFile(stat *unix.Stat_t, dev, ino, links uint64) bool {
	return uint64(stat.Dev) == dev && stat.Ino == ino && stat.Nlink == links && stat.Mode&unix.S_IFMT == unix.S_IFREG
}

// unlinkVerifiedName deliberately re-resolves the name relative to the already
// opened directory immediately before unlinkat. A name which was exchanged for
// another file is left untouched (fail closed).
func unlinkVerifiedName(dirFD int, name string, dev, ino, links uint64) error {
	var current unix.Stat_t
	if err := unix.Fstatat(dirFD, name, &current, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return fmt.Errorf("reopen name before unlink: %w", err)
	}
	if !sameUnixFile(&current, dev, ino, links) {
		return errors.New("file identity changed before unlink")
	}
	return unix.Unlinkat(dirFD, name, 0)
}

func atomicInstallDownloadedFile(stagingRoot, outputPath, temporary string, tempInfo os.FileInfo) (result os.FileInfo, resultErr error) {
	realRoot, err := filepath.EvalSymlinks(stagingRoot)
	if err != nil {
		return nil, err
	}
	rel := filepath.Clean(outputPath)
	parentFD, err := openDirectoryTree(realRoot, filepath.Dir(rel))
	if err != nil {
		return nil, fmt.Errorf("open verified destination parent: %w", err)
	}
	defer unix.Close(parentFD)
	tempParentFD, err := unix.Open(filepath.Dir(temporary), unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	defer unix.Close(tempParentFD)
	tempFD, err := unix.Openat(tempParentFD, filepath.Base(temporary), unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	defer unix.Close(tempFD)
	var before unix.Stat_t
	if err := unix.Fstat(tempFD, &before); err != nil {
		return nil, err
	}
	if !sameUnixFile(&before, statField(tempInfo, "Dev"), statField(tempInfo, "Ino"), 1) {
		return nil, errors.New("download file identity changed before install")
	}
	if installFaultHook != nil {
		if err := installFaultHook("before_link"); err != nil {
			return nil, err
		}
	}
	var linkSource unix.Stat_t
	if err := unix.Fstatat(tempParentFD, filepath.Base(temporary), &linkSource, unix.AT_SYMLINK_NOFOLLOW); err != nil || !sameUnixFile(&linkSource, uint64(before.Dev), before.Ino, 1) {
		return nil, errors.New("download file identity changed before link")
	}
	name := filepath.Base(rel)
	if err := unix.Linkat(tempParentFD, filepath.Base(temporary), parentFD, name, 0); err != nil {
		return nil, err
	}
	rollback := true
	defer func() {
		if rollback {
			if installFaultHook != nil {
				_ = installFaultHook("before_rollback_recheck")
			}
			var owned unix.Stat_t
			if err := unix.Fstat(tempFD, &owned); err != nil {
				resultErr = errors.Join(resultErr, fmt.Errorf("safe rollback identity unavailable: %w", err))
				return
			}
			rollbackErr := unlinkVerifiedName(parentFD, name, uint64(before.Dev), before.Ino, owned.Nlink)
			if rollbackErr != nil {
				resultErr = errors.Join(resultErr, fmt.Errorf("safe rollback refused: %w", rollbackErr))
			}
		}
	}()
	var installed unix.Stat_t
	if err := unix.Fstatat(parentFD, name, &installed, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return nil, err
	}
	if installed.Dev != before.Dev || installed.Ino != before.Ino || installed.Nlink != 2 || installed.Mode&unix.S_IFMT != unix.S_IFREG {
		return nil, errors.New("installed file identity verification failed")
	}
	if installFaultHook != nil {
		if err := installFaultHook("after_link"); err != nil {
			return nil, err
		}
	}
	if installFaultHook != nil {
		if err := installFaultHook("before_temp_recheck"); err != nil {
			return nil, err
		}
	}
	if err := unlinkVerifiedName(tempParentFD, filepath.Base(temporary), uint64(before.Dev), before.Ino, 2); err != nil {
		return nil, err
	}
	if err := unix.Fstatat(parentFD, name, &installed, unix.AT_SYMLINK_NOFOLLOW); err != nil || installed.Dev != before.Dev || installed.Ino != before.Ino || installed.Nlink != 1 {
		return nil, errors.New("installed file link-count verification failed")
	}
	rollback = false
	return tempInfo, nil
}

func statField(info os.FileInfo, name string) uint64 {
	value := reflect.ValueOf(info.Sys())
	if value.Kind() == reflect.Pointer {
		value = value.Elem()
	}
	return value.FieldByName(name).Convert(reflect.TypeOf(uint64(0))).Uint()
}

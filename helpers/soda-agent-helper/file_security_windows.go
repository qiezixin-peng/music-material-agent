//go:build windows

package main

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

var installFaultHook func(string) error

func fileIsReparsePoint(info os.FileInfo) bool {
	data, ok := info.Sys().(*syscall.Win32FileAttributeData)
	return ok && data.FileAttributes&syscall.FILE_ATTRIBUTE_REPARSE_POINT != 0
}

type fileLinkInformation struct {
	ReplaceIfExists byte
	_               [7]byte
	RootDirectory   windows.Handle
	FileNameLength  uint32
	FileName        [1]uint16
}

var ntSetInformationFile = windows.NewLazySystemDLL("ntdll.dll").NewProc("NtSetInformationFile")
var rtlNtStatusToDosError = windows.NewLazySystemDLL("ntdll.dll").NewProc("RtlNtStatusToDosError")

type ioStatusBlock struct {
	Status      uintptr
	Information uintptr
}

type unicodeString struct {
	Length        uint16
	MaximumLength uint16
	Buffer        *uint16
}
type objectAttributes struct {
	Length                   uint32
	RootDirectory            windows.Handle
	ObjectName               *unicodeString
	Attributes               uint32
	SecurityDescriptor       uintptr
	SecurityQualityOfService uintptr
}

var ntOpenFile = windows.NewLazySystemDLL("ntdll.dll").NewProc("NtOpenFile")

func ntError(status uintptr) error {
	code, _, _ := rtlNtStatusToDosError.Call(status)
	return syscall.Errno(code)
}

func openRelativeNoReparse(parent windows.Handle, name string) (windows.Handle, error) {
	wide, err := windows.UTF16FromString(name)
	if err != nil {
		return 0, err
	}
	value := unicodeString{Length: uint16((len(wide) - 1) * 2), MaximumLength: uint16(len(wide) * 2), Buffer: &wide[0]}
	attributes := objectAttributes{Length: uint32(unsafe.Sizeof(objectAttributes{})), RootDirectory: parent, ObjectName: &value, Attributes: 0x40}
	var handle windows.Handle
	var iosb ioStatusBlock
	status, _, _ := ntOpenFile.Call(uintptr(unsafe.Pointer(&handle)), uintptr(windows.DELETE|windows.FILE_READ_ATTRIBUTES|windows.SYNCHRONIZE), uintptr(unsafe.Pointer(&attributes)), uintptr(unsafe.Pointer(&iosb)), uintptr(windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE|windows.FILE_SHARE_DELETE), uintptr(0x00200000|0x00000040))
	if int32(status) < 0 {
		return 0, ntError(status)
	}
	return handle, nil
}

func deleteOpenedLink(handle windows.Handle) error {
	disposition := byte(1)
	var iosb ioStatusBlock
	status, _, _ := ntSetInformationFile.Call(uintptr(handle), uintptr(unsafe.Pointer(&iosb)), uintptr(unsafe.Pointer(&disposition)), 1, 13)
	if int32(status) < 0 {
		return ntError(status)
	}
	return nil
}

func openNoReparse(path string, directory bool) (windows.Handle, error) {
	name, err := windows.UTF16PtrFromString(path)
	if err != nil {
		return 0, err
	}
	flags := uint32(windows.FILE_FLAG_OPEN_REPARSE_POINT)
	if directory {
		flags |= windows.FILE_FLAG_BACKUP_SEMANTICS
	}
	access := uint32(windows.GENERIC_READ)
	if !directory {
		access |= windows.DELETE
	}
	return windows.CreateFile(name, access, windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE|windows.FILE_SHARE_DELETE, nil, windows.OPEN_EXISTING, flags, 0)
}

func atomicInstallDownloadedFile(stagingRoot, outputPath, temporary string, tempInfo os.FileInfo) (os.FileInfo, error) {
	_ = tempInfo
	realRoot, err := filepath.EvalSymlinks(stagingRoot)
	if err != nil {
		return nil, err
	}
	parent := filepath.Join(realRoot, filepath.Dir(filepath.Clean(outputPath)))
	parentHandle, err := openNoReparse(parent, true)
	if err != nil {
		return nil, err
	}
	defer windows.CloseHandle(parentHandle)
	var parentInfo windows.ByHandleFileInformation
	if err := windows.GetFileInformationByHandle(parentHandle, &parentInfo); err != nil || parentInfo.FileAttributes&windows.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
		return nil, errors.New("destination parent is a reparse point")
	}
	tempHandle, err := openNoReparse(temporary, false)
	if err != nil {
		return nil, err
	}
	defer windows.CloseHandle(tempHandle)
	var before windows.ByHandleFileInformation
	if err := windows.GetFileInformationByHandle(tempHandle, &before); err != nil {
		return nil, err
	}
	if before.NumberOfLinks != 1 || before.FileAttributes&windows.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
		return nil, errors.New("invalid download file")
	}
	if installFaultHook != nil {
		if err := installFaultHook("before_link"); err != nil {
			return nil, err
		}
	}
	filename, err := windows.UTF16FromString(filepath.Base(outputPath))
	if err != nil {
		return nil, err
	}
	size := int(unsafe.Offsetof(fileLinkInformation{}.FileName)) + len(filename)*2
	buffer := make([]byte, size)
	link := (*fileLinkInformation)(unsafe.Pointer(&buffer[0]))
	link.RootDirectory = parentHandle
	link.FileNameLength = uint32((len(filename) - 1) * 2)
	copy(unsafe.Slice(&link.FileName[0], len(filename)), filename)
	var iosb ioStatusBlock
	status, _, _ := ntSetInformationFile.Call(uintptr(tempHandle), uintptr(unsafe.Pointer(&iosb)), uintptr(unsafe.Pointer(link)), uintptr(size), 11)
	if int32(status) < 0 {
		return nil, ntError(status)
	}
	installed, err := openRelativeNoReparse(parentHandle, filepath.Base(outputPath))
	if err != nil {
		return nil, err
	}
	rollback := true
	defer func() {
		if rollback {
			_ = deleteOpenedLink(installed)
		}
		windows.CloseHandle(installed)
	}()
	var after windows.ByHandleFileInformation
	err = windows.GetFileInformationByHandle(installed, &after)
	if err != nil || after.VolumeSerialNumber != before.VolumeSerialNumber || after.FileIndexHigh != before.FileIndexHigh || after.FileIndexLow != before.FileIndexLow || after.NumberOfLinks != 2 {
		return nil, errors.New("installed file identity verification failed")
	}
	if installFaultHook != nil {
		if err := installFaultHook("after_link"); err != nil {
			return nil, err
		}
	}
	if err := deleteOpenedLink(tempHandle); err != nil {
		return nil, err
	}
	if err := windows.GetFileInformationByHandle(installed, &after); err != nil || after.NumberOfLinks != 1 {
		return nil, errors.New("installed file link-count verification failed")
	}
	rollback = false
	return tempInfo, nil
}

func fileLinkCount(file *os.File, _ os.FileInfo) (uint64, error) {
	var data syscall.ByHandleFileInformation
	err := syscall.GetFileInformationByHandle(syscall.Handle(file.Fd()), &data)
	return uint64(data.NumberOfLinks), err
}

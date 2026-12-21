# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import os
import stat
import struct
import tarfile
import zipfile
from typing import BinaryIO, Callable, Iterator, List, Optional, Tuple, Type

from django.utils.translation import ugettext as _

MAX_ARCHIVE_BYTES = 500 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10000
MAX_ARCHIVE_METADATA_BYTES = 16 * 1024 * 1024
ARCHIVE_EXTRACT_CHUNK_SIZE = 64 * 1024


class ArchiveLimitError(ValueError):
    """The archive exceeds parser limits or contains an unsupported entry."""


def check_zip_directory_limits(
    file: BinaryIO,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    max_metadata_bytes: int = MAX_ARCHIVE_METADATA_BYTES,
):
    # ZipFile allocates the central directory before exposing infolist().
    record = zipfile._EndRecData(file)
    if record is None:
        raise zipfile.BadZipFile("File is not a ZIP archive")

    remaining = record[zipfile._ECD_SIZE]
    if remaining > max_metadata_bytes:
        raise ArchiveLimitError(_("导入包头部大小超过限制"))
    if record[zipfile._ECD_ENTRIES_TOTAL] > max_members:
        raise ArchiveLimitError(_("导入包文件数量超过限制"))

    start = record[zipfile._ECD_LOCATION] - remaining
    if record[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
        start -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
    if start < 0:
        raise zipfile.BadZipFile("Bad offset for central directory")

    file.seek(start)
    # Check the actual number of records before allocating ZipInfo objects.
    count = 0
    header_struct = struct.Struct(zipfile.structCentralDir)
    while remaining:
        header_data = file.read(header_struct.size)
        if len(header_data) != header_struct.size:
            raise zipfile.BadZipFile("Truncated central directory")
        header = header_struct.unpack(header_data)
        if header[zipfile._CD_SIGNATURE] != zipfile.stringCentralDir:
            raise zipfile.BadZipFile("Bad magic number for central directory")
        extra_size = (
            header[zipfile._CD_FILENAME_LENGTH]
            + header[zipfile._CD_EXTRA_FIELD_LENGTH]
            + header[zipfile._CD_COMMENT_LENGTH]
        )
        remaining -= header_struct.size + extra_size
        if remaining < 0:
            raise zipfile.BadZipFile("Truncated central directory entry")
        count += 1
        if count > max_members:
            raise ArchiveLimitError(_("导入包文件数量超过限制"))
        file.seek(extra_size, os.SEEK_CUR)


def _bounded_tar_info(remaining_metadata_bytes: int) -> Type[tarfile.TarInfo]:
    class BoundedTarInfo(tarfile.TarInfo):
        @classmethod
        def frombuf(cls, buf, encoding, errors):
            nonlocal remaining_metadata_bytes
            member = super(BoundedTarInfo, cls).frombuf(buf, encoding, errors)
            # tarfile reads these records before returning the next ordinary member.
            if member.type in {
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
                tarfile.SOLARIS_XHDTYPE,
                tarfile.GNUTYPE_LONGNAME,
                tarfile.GNUTYPE_LONGLINK,
            }:
                block = tarfile.BLOCKSIZE
                metadata_bytes = (1 + (member.size + block - 1) // block) * block
                if member.size < 0 or metadata_bytes > remaining_metadata_bytes:
                    raise ArchiveLimitError(_("导入包头部大小超过限制"))
                remaining_metadata_bytes -= metadata_bytes
            elif member.type == tarfile.GNUTYPE_SPARSE:
                raise ArchiveLimitError(_("导入包不支持稀疏文件"))
            elif not member.isreg():
                member.check_skipped_size()
            return member

        def check_skipped_size(self):
            if self.size:
                raise ArchiveLimitError(_("导入包非普通文件不能包含数据"))

        def _proc_gnusparse_10(self, next_member, pax_headers, archive):
            # This type stores its sparse map outside the bounded PAX header.
            raise ArchiveLimitError(_("导入包不支持稀疏文件"))

    return BoundedTarInfo


def _normalize_member_path(raw_name: str) -> Optional[str]:
    if not raw_name:
        return None
    if "\x00" in raw_name or raw_name.startswith(("/", "\\")):
        raise ArchiveLimitError(_("导入包包含非法文件路径"))

    normalized = raw_name.replace("\\", "/")
    parts = []
    for part in normalized.split("/"):
        if part in ("", "."):
            continue
        if part == ".." or ":" in part:
            raise ArchiveLimitError(_("导入包包含非法文件路径"))
        parts.append(part)

    if not parts:
        return None
    return "/".join(parts)


def _iter_archive_streams(
    file: BinaryIO,
    *,
    is_zip: bool = False,
    mode: str = "r",
    select_name: Optional[Callable[[str], Optional[str]]] = None,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    max_metadata_bytes: int = MAX_ARCHIVE_METADATA_BYTES,
) -> Iterator[Tuple[str, BinaryIO, int]]:
    """Yield (selected_name, entry_stream, declared_size) under size, count, and metadata bounds."""
    remaining_bytes = max_bytes

    def charge_size(size: int):
        nonlocal remaining_bytes
        if size < 0 or size > remaining_bytes:
            raise ArchiveLimitError(_("导入包解压大小超过限制"))
        # Include unselected and repeated members in the size budget.
        remaining_bytes -= size

    if is_zip:
        check_zip_directory_limits(file, max_members, max_metadata_bytes)
        with zipfile.ZipFile(file, "r") as archive:
            for member in archive.infolist():
                if member.filename.endswith("/"):
                    if member.file_size:
                        raise ArchiveLimitError(_("导入包非普通文件不能包含数据"))
                    continue
                charge_size(member.file_size)
                if stat.S_ISLNK(member.external_attr >> 16):
                    continue
                name = select_name(member.filename) if select_name is not None else member.filename
                if name is not None:
                    with archive.open(member) as entry:
                        yield name, entry, member.file_size
        return

    with tarfile.open(fileobj=file, mode=mode, tarinfo=_bounded_tar_info(max_metadata_bytes)) as archive:
        for index, member in enumerate(archive, 1):
            if index > max_members:
                raise ArchiveLimitError(_("导入包文件数量超过限制"))
            if getattr(member, "sparse", None) is not None:
                raise ArchiveLimitError(_("导入包不支持稀疏文件"))
            if not member.isreg():
                # A PAX record can revise the size after the original header is parsed.
                member.check_skipped_size()
                continue
            charge_size(member.size)
            name = select_name(member.name) if select_name is not None else member.name
            if name is not None:
                entry = archive.extractfile(member)
                if entry is not None:
                    with entry:
                        yield name, entry, member.size


def iter_archive_files(
    file: BinaryIO,
    *,
    is_zip: bool = False,
    mode: str = "r",
    select_name: Optional[Callable[[str], Optional[str]]] = None,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    max_metadata_bytes: int = MAX_ARCHIVE_METADATA_BYTES,
) -> Iterator[Tuple[str, bytes]]:
    """Yield selected filenames and bytes in archive order, charging all members to the limit."""
    for name, entry, expected_size in _iter_archive_streams(
        file,
        is_zip=is_zip,
        mode=mode,
        select_name=select_name,
        max_bytes=max_bytes,
        max_members=max_members,
        max_metadata_bytes=max_metadata_bytes,
    ):
        data = entry.read(expected_size + 1)
        if len(data) > expected_size:
            raise ArchiveLimitError(_("导入包解压大小超过限制"))
        yield name, data


def _write_bounded_entry(entry: BinaryIO, target_path: str, expected_size: int) -> None:
    parent_dir = os.path.dirname(target_path)
    if os.path.isfile(parent_dir) or os.path.isdir(target_path):
        raise ArchiveLimitError(_("导入包包含非法文件路径"))
    try:
        os.makedirs(parent_dir, exist_ok=True)
        written = 0
        with open(target_path, "wb") as out:
            while True:
                chunk = entry.read(ARCHIVE_EXTRACT_CHUNK_SIZE)
                if not chunk:
                    break
                written += len(chunk)
                if written > expected_size:
                    raise ArchiveLimitError(_("导入包解压大小超过限制"))
                out.write(chunk)
    except (IsADirectoryError, NotADirectoryError, FileExistsError) as error:
        raise ArchiveLimitError(_("导入包包含非法文件路径")) from error


def extract_zipfile_to_dir(
    archive: zipfile.ZipFile,
    dest_dir: str,
    *,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    skip_invalid_path: bool = False,
    logger=None,
) -> List[str]:
    """Extract regular members from an open ZipFile into dest_dir under size, count, and path bounds."""
    os.makedirs(dest_dir, exist_ok=True)
    dest_real = os.path.realpath(dest_dir)
    infolist = archive.infolist()
    if len(infolist) > max_members:
        raise ArchiveLimitError(_("导入包文件数量超过限制"))

    remaining_bytes = max_bytes
    extracted_files: List[str] = []
    for member in infolist:
        member_name = member.filename
        if member_name.endswith("/"):
            if member.file_size:
                raise ArchiveLimitError(_("导入包非普通文件不能包含数据"))
            if skip_invalid_path:
                if "\x00" in member_name or member_name.startswith(("/", "\\")):
                    if logger is not None:
                        logger.warning("Skipping zip member outside destination: %s", member_name)
                    continue
                dir_path = os.path.realpath(os.path.join(dest_real, member_name))
                if not dir_path.startswith(dest_real + os.sep) and dir_path != dest_real:
                    if logger is not None:
                        logger.warning("Skipping zip member outside destination: %s", member_name)
                    continue
                if dir_path != dest_real:
                    if os.path.isfile(dir_path):
                        raise ArchiveLimitError(_("导入包包含非法文件路径"))
                    try:
                        os.makedirs(dir_path, exist_ok=True)
                    except (FileExistsError, NotADirectoryError) as error:
                        raise ArchiveLimitError(_("导入包包含非法文件路径")) from error
            else:
                _normalize_member_path(member_name)
            continue

        if member.file_size < 0 or member.file_size > remaining_bytes:
            raise ArchiveLimitError(_("导入包解压大小超过限制"))
        remaining_bytes -= member.file_size

        if stat.S_ISLNK(member.external_attr >> 16):
            if logger is not None:
                logger.warning("Skipping zip symlink member: %s", member_name)
            continue

        if skip_invalid_path:
            if not member_name or "\x00" in member_name or member_name.startswith(("/", "\\")):
                if logger is not None:
                    logger.warning("Skipping zip member outside destination: %s", member_name)
                continue
            target_path = os.path.realpath(os.path.join(dest_real, member_name))
            if not target_path.startswith(dest_real + os.sep) and target_path != dest_real:
                if logger is not None:
                    logger.warning("Skipping zip member outside destination: %s", member_name)
                continue
            if target_path == dest_real:
                continue
            rel_path = os.path.relpath(target_path, dest_real).replace(os.sep, "/")
        else:
            rel_path = _normalize_member_path(member_name)
            if rel_path is None:
                continue
            target_path = os.path.realpath(os.path.join(dest_real, *rel_path.split("/")))
            if not target_path.startswith(dest_real + os.sep):
                raise ArchiveLimitError(_("导入包包含非法文件路径"))

        with archive.open(member) as entry:
            _write_bounded_entry(entry, target_path, member.file_size)
        extracted_files.append(rel_path)

    return extracted_files


def extract_archive_to_dir(
    file: BinaryIO,
    dest_dir: str,
    *,
    is_zip: bool = False,
    mode: str = "r",
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    max_metadata_bytes: int = MAX_ARCHIVE_METADATA_BYTES,
) -> List[str]:
    """Extract regular archive entries to dest_dir under size, count, metadata, and path bounds."""
    if is_zip:
        check_zip_directory_limits(file, max_members, max_metadata_bytes)
        with zipfile.ZipFile(file, "r") as archive:
            return extract_zipfile_to_dir(archive, dest_dir, max_bytes=max_bytes, max_members=max_members)

    os.makedirs(dest_dir, exist_ok=True)
    dest_real = os.path.realpath(dest_dir)
    extracted_files: List[str] = []

    for rel_path, entry, expected_size in _iter_archive_streams(
        file,
        is_zip=False,
        mode=mode,
        select_name=_normalize_member_path,
        max_bytes=max_bytes,
        max_members=max_members,
        max_metadata_bytes=max_metadata_bytes,
    ):
        target_path = os.path.realpath(os.path.join(dest_real, *rel_path.split("/")))
        if not target_path.startswith(dest_real + os.sep):
            raise ArchiveLimitError(_("导入包包含非法文件路径"))
        _write_bounded_entry(entry, target_path, expected_size)
        extracted_files.append(rel_path)

    return extracted_files

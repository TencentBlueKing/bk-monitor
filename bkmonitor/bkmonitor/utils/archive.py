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
import struct
import tarfile
import zipfile
from collections.abc import Callable, Iterator
from typing import BinaryIO

from django.utils.translation import gettext as _

MAX_ARCHIVE_BYTES = 500 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10_000
MAX_ARCHIVE_METADATA_BYTES = 16 * 1024 * 1024


class ArchiveLimitError(ValueError):
    """The archive exceeds the parser limits or uses an unsupported member type."""


def _check_zip_directory_limits(file: BinaryIO, max_members: int, max_metadata_bytes: int):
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


def _bounded_tar_info(remaining_metadata_bytes: int) -> type[tarfile.TarInfo]:
    class BoundedTarInfo(tarfile.TarInfo):
        @classmethod
        def frombuf(cls, buf, encoding, errors):
            nonlocal remaining_metadata_bytes
            member = super().frombuf(buf, encoding, errors)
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

        def _proc_gnusparse_10(self, next_member, archive, pax_headers):
            # This type stores its sparse map outside the bounded PAX header.
            raise ArchiveLimitError(_("导入包不支持稀疏文件"))

    return BoundedTarInfo


def iter_archive_files(
    file: BinaryIO,
    *,
    is_zip: bool = False,
    select_name: Callable[[str], str | None] | None = None,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    max_metadata_bytes: int = MAX_ARCHIVE_METADATA_BYTES,
) -> Iterator[tuple[str, bytes]]:
    """Yield selected filenames and bytes in archive order, charging all members to the limit."""
    remaining_bytes = max_bytes

    def charge_size(size: int):
        nonlocal remaining_bytes
        if size < 0 or size > remaining_bytes:
            raise ArchiveLimitError(_("导入包解压大小超过限制"))
        # Include unselected and repeated members in the size budget.
        remaining_bytes -= size

    if is_zip:
        _check_zip_directory_limits(file, max_members, max_metadata_bytes)
        with zipfile.ZipFile(file, "r") as archive:
            for member in archive.infolist():
                charge_size(member.file_size)
                name = select_name(member.filename) if select_name is not None else member.filename
                if name is not None:
                    with archive.open(member) as entry:
                        yield name, entry.read(member.file_size)
        return

    with tarfile.open(fileobj=file, tarinfo=_bounded_tar_info(max_metadata_bytes)) as archive:
        for index, member in enumerate(archive, 1):
            if index > max_members:
                raise ArchiveLimitError(_("导入包文件数量超过限制"))
            if member.sparse is not None:
                raise ArchiveLimitError(_("导入包不支持稀疏文件"))
            if not member.isreg():
                # A PAX record can revise the size after the original header is parsed.
                member.check_skipped_size()
                continue
            charge_size(member.size)
            name = select_name(member.name) if select_name is not None else member.name
            if name is not None:
                with archive.extractfile(member) as entry:
                    yield name, entry.read(member.size)

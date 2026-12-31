"""Additional document and media formats. No archive extraction to disk."""

import io
import json
import re
import struct
import wave
import zipfile
import zlib
from pathlib import PurePosixPath
from xml.parsers import expat

from PIL import Image

from .store import Problem

TEXT = {
    "md": "text/markdown",
    "log": "text/plain",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "json": "application/json",
}
IMAGE = {"gif": "GIF", "webp": "WEBP", "bmp": "BMP"}
OFFICE = {
    "docx": ("word/document.xml", "document", "wordprocessingml.document"),
    "xlsx": ("xl/workbook.xml", "workbook", "spreadsheetml.sheet"),
    "pptx": ("ppt/presentation.xml", "presentation", "presentationml.presentation"),
}
OPEN = {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}
MEDIA = {"mp4": "video/mp4", "m4a": "audio/mp4", "wav": "audio/wav"}
CATEGORIES = {
    "Documents": ("pdf", "docx", "odt", "txt", "md", "log"),
    "Spreadsheets": ("xlsx", "ods", "csv", "tsv"),
    "Presentations": ("pptx", "odp"),
    "Images": ("jpg", "jpeg", "png", "gif", "webp", "bmp"),
    "Media": tuple(MEDIA),
    "Data": ("json",),
}
EXTENSIONS = sorted(x for group in CATEGORIES.values() for x in group)
ACCEPT = ",".join("." + x for x in EXTENSIONS)
MIB = 1024**2


def expect(ok):
    if not ok:
        raise ValueError


def xml_info(data):
    # Check structure without building an in-memory XML tree or resolving entities.
    parser = expat.ParserCreate(namespace_separator="|")
    root = []
    types = {}

    def reject(*args):
        raise ValueError

    def tag(name, attrs):
        short = name.split("|")[-1]
        if not root:
            root.append(short)
        if short == "Default" and attrs.get("Extension", "").lower() == "bin":
            types["*.bin"] = attrs.get("ContentType", "")
        if short == "Override":
            types[attrs.get("PartName", "")] = attrs.get("ContentType", "")
        if short in {"script", "encryption-data", "event-listener"}:
            raise ValueError
        if (
            short == "Relationship"
            and attrs.get("TargetMode", "").lower() == "external"
        ):
            expect(
                attrs.get("Type", "").endswith("/hyperlink")
                and attrs.get("Target", "")
                .lower()
                .startswith(("http://", "https://", "mailto:"))
            )

    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    parser.StartElementHandler = tag
    parser.Parse(data, True)
    return root[0], types


def office(ext, data):
    expect(data.startswith(b"PK\x03\x04"))
    # Limit index size before constructing ZipInfo objects. ZIP64 and multipart
    # containers are outside this small-document policy.
    end = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    expect(end >= 0 and len(data) - end >= 22)
    _, disk, central, here, count, size, offset, comment = struct.unpack_from(
        "<4s4H2IH", data, end
    )
    expect(
        disk == central == 0
        and here == count
        and 0 < count <= 1500
        and size <= 512 * 1024
        and offset + size == end
        and end + 22 + comment == len(data)
    )
    names = set()
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        expect(len(z.infolist()) == count)
        for f in z.infolist():
            name = f.filename.casefold()
            expect(
                name
                and f.orig_filename == f.filename
                and len(name) <= 300
                and name not in names
                and not name.startswith("/")
                and ".." not in PurePosixPath(name).parts
                and "\\" not in name
                and ":" not in name
            )
            names.add(name)
            expect(
                not f.flag_bits & 1
                and f.compress_type in (0, 8)
                and f.file_size <= 20 * MIB
            )
            total += f.file_size
            expect(total <= 64 * MIB and f.file_size <= max(MIB, f.compress_size * 250))
            expect(
                not any(
                    x in name
                    for x in (
                        "vbaproject",
                        "vbadata",
                        "activex/",
                        "embeddings/",
                        "externallinks/",
                        "macrosheets/",
                        "basic/",
                        "scripts/",
                        "oleobject",
                        "objectreplacements/",
                    )
                )
            )
            expect(
                not name.endswith(
                    (
                        ".exe",
                        ".dll",
                        ".js",
                        ".bat",
                        ".vbs",
                        ".ps1",
                        ".html",
                        ".hta",
                        ".com",
                        ".cmd",
                        ".zip",
                        ".msi",
                        ".lnk",
                    )
                )
            )
            if name.endswith(".bin"):
                folder = {"pptx": "ppt", "docx": "word", "xlsx": "xl"}.get(ext)
                expect(
                    folder
                    and re.fullmatch(
                        folder + r"/printersettings/printersettings[0-9]+\.bin", name
                    )
                    and f.file_size <= 128 * 1024
                )
        if ext in OFFICE:
            path, root, suffix = OFFICE[ext]
            mime = "application/vnd.openxmlformats-officedocument." + suffix
            expect(z.getinfo("[Content_Types].xml").file_size <= 512 * 1024)
            manifest = z.read("[Content_Types].xml")
            expect(
                not re.search(
                    b"macroenabled|vbaproject|activex|oleobject", manifest, re.I
                )
            )
            kind, types = xml_info(manifest)
            for filename in z.namelist():
                if filename.casefold().endswith(".bin"):
                    expected = (
                        "application/vnd.openxmlformats-officedocument."
                        + suffix.split(".")[0]
                        + ".printerSettings"
                    )
                    expect(types.get("/" + filename, types.get("*.bin")) == expected)
            expect(kind == "Types" and types.get("/" + path) == mime + ".main+xml")
            expect(xml_info(z.read(path))[0] == root and "_rels/.rels" in names)
        else:
            mime = "application/vnd.oasis.opendocument." + OPEN[ext]
            expect(
                z.getinfo("mimetype").file_size < 128
                and z.read("mimetype") == mime.encode()
            )
            expect(xml_info(z.read("META-INF/manifest.xml"))[0] == "manifest")
            expect(xml_info(z.read("content.xml"))[0] == "document-content")
        for f in z.infolist():
            if f.filename.lower().endswith(".rels"):
                expect(f.file_size <= 512 * 1024)
                expect(xml_info(z.read(f))[0] == "Relationships")
        expect(z.testzip() is None)
    return mime


def check_media(ext, data):
    if ext == "wav":
        with wave.open(io.BytesIO(data), "rb") as src:
            size = src.getnframes() * src.getnchannels() * src.getsampwidth()
            expect(
                0 < size <= len(data)
                and src.getframerate() > 0
                and len(src.readframes(src.getnframes())) == size
            )
    else:
        pos = 0
        boxes = set()
        for _ in range(2048):
            if pos == len(data):
                break
            size, kind = struct.unpack_from(">I4s", data, pos)
            header = 8
            if size == 1:
                size = struct.unpack_from(">Q", data, pos + 8)[0]
                header = 16
            if size == 0:
                size = len(data) - pos
            expect(header <= size <= len(data) - pos)
            if pos == 0:
                expect(
                    kind == b"ftyp"
                    and size >= header + 8
                    and data[header : header + 4]
                    in (
                        b"isom",
                        b"iso2",
                        b"mp41",
                        b"mp42",
                        b"avc1",
                        b"M4A ",
                        b"dash",
                        b"iso5",
                        b"iso6",
                    )
                )
            if size > header:
                boxes.add(kind)
            pos += size
        expect(pos == len(data) and {b"ftyp", b"moov", b"mdat"} <= boxes)
    return MEDIA[ext]


def extra(name, extension, data):
    ext = extension[1:]
    if ext == "json" and len(data) > 2 * MIB:
        raise Problem(
            "JSON files can be up to 2 MiB. Split the data into smaller files.", 413
        )
    if ext not in EXTENSIONS:
        raise Problem("This file type is not supported. Check the list in Upload file.")
    try:
        if ext in TEXT:
            value = data.decode("utf-8-sig")
            expect(
                "\x00" not in value
                and not value.lstrip().startswith("#!")
                and not re.search(
                    r"<\s*(?:!doctype|html|script|iframe|svg|body|object|embed|form)\b",
                    value,
                    re.I,
                )
            )
            if ext == "json":
                expect(len(data) <= 2 * MIB)
                json.loads(value)
            mime = TEXT[ext]
        elif ext in IMAGE:
            with Image.open(io.BytesIO(data), formats=[IMAGE[ext]]) as im:
                expect(im.format == IMAGE[ext] and im.width * im.height <= 16000000)
                im.verify()
            mime = "image/" + ext
        elif ext in MEDIA:
            mime = check_media(ext, data)
        else:
            mime = office(ext, data)
    except (
        ArithmeticError,
        ValueError,
        SyntaxError,
        OSError,
        Image.DecompressionBombError,
        EOFError,
        IndexError,
        KeyError,
        RuntimeError,
        zipfile.BadZipFile,
        struct.error,
        wave.Error,
        zlib.error,
        expat.ExpatError,
        LookupError,
    ) as exc:
        if ext == "json":
            reason = "Choose valid JSON saved as UTF-8. Check the brackets, quotes and commas."
        elif ext in TEXT:
            reason = "Save the file as UTF-8 text without active content."
        elif ext in IMAGE:
            reason = "Export a valid image in the selected format with no more than 16 million pixels."
        elif ext in MEDIA:
            reason = (
                "We could not read this media file. Export it again as MP4, M4A or WAV."
            )
        else:
            reason = "Save an unprotected document without macros or embedded objects and check the document limits."
        raise Problem(reason) from exc
    return name, data, mime

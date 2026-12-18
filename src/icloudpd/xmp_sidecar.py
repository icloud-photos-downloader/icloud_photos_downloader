"""Generate XMP sidecar file from photo asset record"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import plistlib
import stat
import tempfile
import zlib
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from io import BufferedReader
from pathlib import Path
from typing import Any, Callable, NamedTuple, TypeVar
from xml.etree import ElementTree

from foundation import version_info
from pyicloud_ipd.version_size import AssetVersionSize

exif_tool = None


class XMPMetadata(NamedTuple):
    XMPToolkit: str
    Title: str | None
    Description: str | None
    Orientation: int | None
    Make: str | None
    DigitalSourceType: str | None
    Keywords: list[str] | None
    GPSAltitude: float | None
    GPSLatitude: float | None
    GPSLongitude: float | None
    GPSSpeed: float | None
    GPSTimeStamp: datetime | None
    CreateDate: datetime | None
    Rating: int | None


def metadata_for_version(record: dict[str, Any], size: AssetVersionSize) -> XMPMetadata:
    metadata = build_metadata(record)
    if size == AssetVersionSize.ADJUSTED:
        # The adjusted image is already upright. Applying the edit again rotates it twice.
        return metadata._replace(Orientation=None)
    return metadata


def render_xmp(record: dict[str, Any], size: AssetVersionSize) -> bytes:
    """Compare the exported XML, including version-specific normalization."""
    content: bytes = ElementTree.tostring(
        generate_xml(metadata_for_version(record, size)), encoding="utf-8", xml_declaration=True
    )
    return content


class Sidecar(NamedTuple):
    master_id: str
    record_name: str
    digest: bytes
    protected: bool


class PendingUpdate(NamedTuple):
    size: AssetVersionSize
    original: bytes
    offset: int | None
    length: int


def open_sidecar(target: Path) -> BufferedReader:
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"unsafe XMP destination {target}")
    return target.open("rb")


def sidecar_digest(target: Path) -> bytes:
    with open_sidecar(target) as source:
        return hashlib.file_digest(source, "sha256").digest()


class SidecarTracker:
    """Write missing XMPs immediately. Only an existing file needs a conflict check before refresh."""

    def __init__(self, logger: logging.Logger, refresh: bool, dry_run: bool) -> None:
        self.logger = logger
        self.refresh = refresh
        self.dry_run = dry_run
        self._seen: dict[str, Sidecar] = {}
        self._conflicts: set[str] = set()
        self._invalid: set[str] = set()
        self.shared_masters: dict[str, set[str]] = {}
        # A later page may veto an update. Bound the XML buffer independently of
        # library size and never store the raw iCloud records or signed URLs.
        self._pending: dict[str, PendingUpdate] = {}
        # core_single_run closes the buffer in its finally block, including on retries.
        self._buffer = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)  # noqa: SIM115

    def close(self) -> None:
        self._buffer.close()

    def add(
        self, path: str, master_id: str, record: dict[str, Any], size: AssetVersionSize
    ) -> tuple[str, bytes] | None:
        """Return the original owner and bytes to install now, or None to leave the file alone."""
        if path in self._invalid:
            return None
        target = Path(path + ".xmp")
        try:
            name = record.get("recordName")
            if not isinstance(name, str) or not name:
                raise ValueError("missing asset record name")
            content = render_xmp(record, size)
            digest = hashlib.sha256(content).digest()
            previous = self._seen.get(path)
            if previous is None:
                existed = os.path.lexists(target)
                self._seen[path] = Sidecar(master_id, name, digest, existed)
                if not existed:
                    return master_id, content
                if self.refresh and not self.dry_run:
                    original = sidecar_digest(target)
                    # Reuse the on-disk bytes for an unchanged candidate. Only
                    # changed metadata needs space in the temporary buffer.
                    offset = None
                    if original != digest:
                        offset = self._buffer.tell()
                        self._buffer.write(content)
                    self._pending[path] = PendingUpdate(size, original, offset, len(content))
                return None

            if not previous.protected and (
                previous.master_id != master_id or previous.digest != digest
            ):
                self.shared_masters.setdefault(path, {previous.master_id}).add(master_id)
            if previous.record_name == name:
                return None
            if previous.digest != digest and path not in self._conflicts:
                self._conflicts.add(path)
                self._pending.pop(path, None)
                if previous.protected:
                    self.logger.warning("Conflicting XMP metadata: keeping existing %s", target)
                else:
                    self.logger.warning(
                        "Conflicting XMP metadata for %s: using the lowest asset record name",
                        target,
                    )
            if previous.protected or previous.record_name < name:
                return None
            # A lower name wins even if its metadata matches. A third entry
            # must be compared with the lowest name seen so far.
            if previous.digest == digest:
                self._seen[path] = previous._replace(record_name=name)
                return None
            if not self.dry_run and sidecar_digest(target) != previous.digest:
                raise ValueError("sidecar changed since this run created it")
            self._seen[path] = previous._replace(record_name=name, digest=digest)
            return previous.master_id, content
        except Exception as error:
            self._invalid.add(path)
            self._pending.pop(path, None)
            self.logger.warning("Could not prepare XMP sidecar %s: %s", target, error)
            return None

    def updates(self) -> Iterator[tuple[str, str, bytes, AssetVersionSize]]:
        """Only refresh unambiguous sidecars that have not changed during the scan."""
        for path, update in self._pending.items():
            try:
                target = Path(path + ".xmp")
                if update.offset is None:
                    with open_sidecar(target) as current:
                        content = current.read(update.length + 1)
                else:
                    if sidecar_digest(target) != update.original:
                        raise ValueError("sidecar changed during the scan")
                    self._buffer.seek(update.offset)
                    content = self._buffer.read(update.length)
                seen = self._seen[path]
                if hashlib.sha256(content).digest() != seen.digest:
                    raise ValueError("sidecar changed or incomplete XMP update")
                yield path, seen.master_id, content, update.size
            except (OSError, ValueError) as error:
                self.logger.warning("Keeping existing XMP sidecar %s.xmp: %s", path, error)

    def matches(self, path: str) -> bool:
        """Check what is actually on disk before relying on the sidecar."""
        try:
            return (
                path not in self._invalid
                and sidecar_digest(Path(path + ".xmp")) == self._seen[path].digest
            )
        except (KeyError, OSError, ValueError):
            return False

    def can_delete(self, paths: tuple[str, ...]) -> bool:
        media = [p.removesuffix(".xmp") for p in paths if p.endswith(".xmp")]
        return bool(media) and all(p not in self._conflicts and self.matches(p) for p in media)

    def protect_deleted(self, paths: tuple[str, ...]) -> None:
        """A later entry must not replace the only metadata left for a deleted item."""
        for path in paths:
            if path.endswith(".xmp"):
                media = path.removesuffix(".xmp")
                self._seen[media] = self._seen[media]._replace(protected=True)
                self._pending.pop(media, None)


def generate_xmp_file(
    logger: logging.Logger,
    download_path: str,
    asset_record: dict[str, Any] | bytes,
    dry_run: bool,
    version_size: AssetVersionSize,
    write_content: Callable[[bytes], None] | None = None,
) -> bytes | None:
    """Return the exact bytes written, or None when the sidecar was left alone."""
    sidecar_path: str = download_path + ".xmp"
    can_write_file: bool = True
    if os.path.exists(sidecar_path) and os.path.getsize(sidecar_path) != 0:
        can_write_file = False
        try:
            root = ElementTree.parse(sidecar_path).getroot()
            xmptk_value = root.attrib.get("{adobe:ns:meta/}xmptk")
            from foundation.string_utils import startswith

            starts_with_icloudpd = startswith("icloudpd")

            if not xmptk_value or not starts_with_icloudpd(xmptk_value):
                logger.info(f"Not overwriting XMP file {sidecar_path} created by {xmptk_value}")
            else:
                can_write_file = True
        except ElementTree.ParseError as e:
            logger.info(f"Not overwriting XMP file {sidecar_path} due to parser error: {e}")

    # decode asset record fields
    # for k in asset_record['fields']:
    #    if asset_record["fields"][k]['type'] == "ENCRYPTED_BYTES":
    #         try:
    #             asset_record["fields"][k]['decoded'] = plistlib.loads(base64.b64decode(asset_record['fields'][k]['value']), fmt=plistlib.FMT_BINARY)
    #         except plistlib.InvalidFileException:
    #             try:
    #                 asset_record["fields"][k]['decoded'] =  json.loads(zlib.decompress(base64.b64decode(asset_record['fields'][k]['value']),-zlib.MAX_WBITS))
    #             except Exception as e:
    #                 asset_record["fields"][k]['decoded'] = base64.b64decode(asset_record['fields'][k]['value']).decode("utf-8")
    # json.dump(asset_record["fields"],         open(download_path + ".ar.json", "w"),         indent=4,        default=str,        sort_keys=True)

    if can_write_file:
        # a sidecar is extra metadata: failing to write one must not stop the download run
        try:
            content = (
                asset_record
                if isinstance(asset_record, bytes)
                else render_xmp(asset_record, version_size)
            )
            if not dry_run:
                if write_content is None:
                    Path(sidecar_path).write_bytes(content)
                else:
                    write_content(content)
                return content
        except Exception as e:
            logger.warning(f"Could not write XMP sidecar {sidecar_path}: {e}")
    return None


T = TypeVar("T")


def decode_or_none(decode: Callable[[], T]) -> T | None:
    """Decode an optional field; data iCloud sends in an unexpected format is left out"""
    try:
        return decode()
    except (zlib.error, ValueError):
        # ValueError covers bad base64, JSON, UTF-8 and plist data
        return None


def build_metadata(asset_record: dict[str, Any]) -> XMPMetadata:
    """Build XMP metadata from asset record"""

    title = None
    if "captionEnc" in asset_record["fields"]:
        title = decode_or_none(
            lambda: base64.b64decode(asset_record["fields"]["captionEnc"]["value"]).decode("utf-8")
        )

    description = None
    if "extendedDescEnc" in asset_record["fields"]:
        description = decode_or_none(
            lambda: base64.b64decode(asset_record["fields"]["extendedDescEnc"]["value"]).decode(
                "utf-8"
            )
        )

    # adjustementSimpleDataEnc can be one of three formats:
    # - a binary plist - starting with 'bplist00' ( YnBsaXN0MD once encoded), seemingly used for some videos metadata (slow motion range etc)
    # - a CRDT (Conflict-free Replicated Data Types) - starting with 'crdt' (Y3JkdA once encoded) - used for drawings and annotations on photos and screenshots
    # - a zlib compressed JSON - used for simple photo metadata adjustments (orientation etc)
    # for exporting metadata, we only consider the JSON data, but it's the only one that doesn't have a predictable start pattern, so we check by excluding the other two
    orientation = None
    from foundation.predicates import not_
    from foundation.string_utils import startswith

    if "adjustmentSimpleDataEnc" in asset_record["fields"]:
        data_value = asset_record["fields"]["adjustmentSimpleDataEnc"]["value"]
        is_not_crdt = not_(startswith("Y3JkdA"))
        is_not_bplist = not_(startswith("YnBsaXN0MD"))

        if is_not_crdt(data_value) and is_not_bplist(data_value):  # not "crdt" and not "bplist00"
            adjustments = decode_or_none(
                lambda: json.loads(zlib.decompress(base64.b64decode(data_value), -zlib.MAX_WBITS))
            )
            if (
                isinstance(adjustments, dict)
                and "metadata" in adjustments
                and "orientation" in adjustments["metadata"]
            ):
                orientation = adjustments["metadata"]["orientation"]

    make, digital_source_type = None, None
    if (
        "assetSubtypeV2" in asset_record["fields"]
        and int(asset_record["fields"]["assetSubtypeV2"]["value"]) == 3
    ):
        make = "Screenshot"
        digital_source_type = "screenCapture"

    keywords = None
    if "keywordsEnc" in asset_record["fields"] and len(asset_record["fields"]["keywordsEnc"]) > 0:
        keywords = decode_or_none(
            lambda: plistlib.loads(base64.b64decode(asset_record["fields"]["keywordsEnc"]["value"]))
        )

    location = None
    if "locationEnc" in asset_record["fields"]:
        location = decode_or_none(
            lambda: plistlib.loads(base64.b64decode(asset_record["fields"]["locationEnc"]["value"]))
        )
    if isinstance(location, dict):
        gps_altitude = location.get("alt")
        gps_latitude = location.get("lat")
        gps_longitude = location.get("lon")
        gps_speed = location.get("speed")
        gps_timestamp = (
            location.get("timestamp") if isinstance(location.get("timestamp"), datetime) else None
        )
    else:
        gps_altitude, gps_latitude, gps_longitude, gps_speed, gps_timestamp = (
            None,
            None,
            None,
            None,
            None,
        )

    create_date = None
    if "assetDate" in asset_record["fields"]:
        timezone_offset = 0
        if "timeZoneOffset" in asset_record["fields"]:
            timezone_offset = asset_record["fields"]["timeZoneOffset"]["value"]
        create_date = datetime.fromtimestamp(
            int(asset_record["fields"]["assetDate"]["value"]) / 1000,
            tz=timezone(timedelta(seconds=timezone_offset)),
        )

    rating = None
    # Hidden or Deleted Photos should be marked as rejected (needs running as --album "Hidden" or --album "Recently Deleted")
    if (
        "isHidden" in asset_record["fields"] and asset_record["fields"]["isHidden"]["value"] == 1
    ) or (
        "isDeleted" in asset_record["fields"] and asset_record["fields"]["isDeleted"]["value"] == 1
    ):
        rating = -1  # -1 means rejected: https://www.iptc.org/std/photometadata/specification/IPTC-PhotoMetadata#image-rating
    # only mark photo as favorite if not hidden or deleted
    elif (
        "isFavorite" in asset_record["fields"]
        and asset_record["fields"]["isFavorite"]["value"] == 1
    ):
        rating = 5

    return XMPMetadata(
        XMPToolkit="icloudpd " + version_info.version + "+" + version_info.commit_sha,
        Title=title,
        Description=description,
        Orientation=orientation,
        Make=make,
        DigitalSourceType=digital_source_type,
        Keywords=keywords,
        GPSAltitude=gps_altitude,
        GPSLatitude=gps_latitude,
        GPSLongitude=gps_longitude,
        GPSSpeed=gps_speed,
        GPSTimeStamp=gps_timestamp,
        CreateDate=create_date,
        Rating=rating,
    )


def without_invalid_xml_characters(text: str) -> str:
    """Drop the characters XML 1.0 cannot represent (most control characters, lone
    surrogates): written as they are, they make the whole sidecar unparseable"""
    return "".join(
        character
        for character in text
        if character in "\t\n\r"
        or "\x20" <= character <= "\ud7ff"
        or "\ue000" <= character <= "\ufffd"
        or "\U00010000" <= character <= "\U0010ffff"
    )


def generate_xml(metadata: XMPMetadata) -> ElementTree.Element:
    # Create the root element
    xml_doc = ElementTree.Element(
        "x:xml_doc", {"xmlns:x": "adobe:ns:meta/", "x:xmptk": metadata.XMPToolkit}
    )

    # Create the RDF element
    rdf = ElementTree.SubElement(
        xml_doc, "rdf:RDF", {"xmlns:rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#"}
    )

    # Create the Description elements
    description_dc = ElementTree.Element(
        "rdf:Description",
        {
            "rdf:about": "",
            "xmlns:dc": "http://purl.org/dc/elements/1.1/",
        },
    )
    description_exif = ElementTree.Element(
        "rdf:Description",
        {
            "rdf:about": "",
            "xmlns:exif": "http://ns.adobe.com/exif/1.0/",
        },
    )
    description_iptc4xmpext = ElementTree.Element(
        "rdf:Description",
        {
            "rdf:about": "",
            "xmlns:Iptc4xmpExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/",
        },
    )
    description_photoshop = ElementTree.Element(
        "rdf:Description",
        {
            "rdf:about": "",
            "xmlns:photoshop": "http://ns.adobe.com/photoshop/1.0/",
        },
    )
    description_tiff = ElementTree.Element(
        "rdf:Description",
        {
            "rdf:about": "",
            "xmlns:tiff": "http://ns.adobe.com/tiff/1.0/",
        },
    )
    description_xmp = ElementTree.Element(
        "rdf:Description",
        {
            "rdf:about": "",
            "xmlns:xmp": "http://ns.adobe.com/xap/1.0/",
        },
    )
    title = without_invalid_xml_characters(metadata.Title) if metadata.Title else None
    if title:
        ElementTree.SubElement(description_dc, "dc:title").text = title
    description = (
        without_invalid_xml_characters(metadata.Description) if metadata.Description else None
    )
    if description:
        ElementTree.SubElement(description_dc, "dc:description").text = description

    if metadata.Orientation:
        ElementTree.SubElement(description_tiff, "tiff:Orientation").text = str(
            metadata.Orientation
        )
    if metadata.Make:
        ElementTree.SubElement(description_tiff, "tiff:Make").text = metadata.Make
    if metadata.DigitalSourceType:
        ElementTree.SubElement(
            description_iptc4xmpext, "Iptc4xmpExt:DigitalSourceType"
        ).text = metadata.DigitalSourceType

    if metadata.Keywords:
        subject = ElementTree.SubElement(description_dc, "dc:subject")
        seq = ElementTree.SubElement(subject, "rdf:Seq")
        for keyword in metadata.Keywords:
            ElementTree.SubElement(seq, "rdf:li").text = without_invalid_xml_characters(keyword)

    if metadata.GPSAltitude:
        ElementTree.SubElement(description_exif, "exif:GPSAltitude").text = str(
            metadata.GPSAltitude
        )
    if metadata.GPSLatitude is not None:
        ElementTree.SubElement(description_exif, "exif:GPSLatitude").text = str(
            metadata.GPSLatitude
        )
    if metadata.GPSLongitude is not None:
        ElementTree.SubElement(description_exif, "exif:GPSLongitude").text = str(
            metadata.GPSLongitude
        )
    if metadata.GPSSpeed:
        ElementTree.SubElement(description_exif, "exif:GPSSpeed").text = str(metadata.GPSSpeed)
    if metadata.GPSTimeStamp:
        ElementTree.SubElement(
            description_exif, "exif:GPSTimeStamp"
        ).text = metadata.GPSTimeStamp.strftime("%Y-%m-%dT%H:%M:%S%z")

    if metadata.CreateDate:
        ElementTree.SubElement(
            description_xmp, "xmp:CreateDate"
        ).text = metadata.CreateDate.strftime("%Y-%m-%dT%H:%M:%S%z")
        ElementTree.SubElement(
            description_photoshop, "photoshop:DateCreated"
        ).text = metadata.CreateDate.strftime(
            "%Y-%m-%dT%H:%M:%S%z"
        )  # Apple Photos uses this field when exporting an XMP sidecar

    if metadata.Rating:
        ElementTree.SubElement(description_xmp, "xmp:Rating").text = str(metadata.Rating)
    if len(list(description_dc)) > 0:
        rdf.append(description_dc)
    if len(list(description_exif)) > 0:
        rdf.append(description_exif)
    if len(list(description_iptc4xmpext)) > 0:
        rdf.append(description_iptc4xmpext)
    if len(list(description_photoshop)) > 0:
        rdf.append(description_photoshop)
    if len(list(description_tiff)) > 0:
        rdf.append(description_tiff)
    if len(list(description_xmp)) > 0:
        rdf.append(description_xmp)

    return xml_doc

"""Generate XMP sidecar file from photo asset record"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import plistlib
import stat
import zlib
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, NamedTuple, TypeVar
from xml.etree import ElementTree

from foundation import version_info
from pyicloud_ipd.version_size import AssetVersionSize

if TYPE_CHECKING:
    from icloudpd.autodelete_manifest import AutoDeleteManifest
    from icloudpd.prune import FileRecord, PruneSnapshot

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
    protected: bool = False
    link: tuple[int, int] | None = None
    simulated_creation: bool = False


def _sidecar_stat(target: Path) -> tuple[os.stat_result | None, tuple[int, int] | None]:
    """Return file metadata and the identity of an existing link, if any."""
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None, None
    symlink = stat.S_ISLNK(info.st_mode)
    link = (info.st_dev, info.st_ino) if symlink or info.st_nlink > 1 else None
    if symlink:
        try:
            info = target.stat()
        except FileNotFoundError:
            return None, link  # Never create the destination of a dangling link.
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"unsafe XMP destination {target}")
    return info, link


class InvalidXMPError(ValueError):
    """The existing sidecar is unusable and was left untouched."""

    def __init__(self, reason: str, *, encoding: bool = False) -> None:
        advice = (
            "Keep the original and export a UTF-8 copy with your XMP editor."
            if encoding
            else "Repair or remove the .xmp file. "
            "icloudpd recreates missing sidecars on the next export."
        )
        super().__init__(f"{reason}. {advice}")


def _read_xmp_toolkit(target: Path) -> str | None:
    try:
        root = ElementTree.parse(target).getroot()
    except ElementTree.ParseError as error:
        raise InvalidXMPError(f"cannot parse existing XMP: {error}") from error
    except (LookupError, ValueError) as error:
        raise InvalidXMPError(f"unsupported encoding: {error}", encoding=True) from error
    return root.attrib.get("{adobe:ns:meta/}xmptk")


def verified_fingerprint(target: Path, writer: Sidecar) -> FileRecord:
    """Only trust the original link and the exact bytes exported in this run."""
    info, link = _sidecar_stat(target)
    if info is None or link != writer.link:
        raise ValueError(f"cannot verify XMP sidecar {target}")
    with target.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != writer.digest.hex():
        raise ValueError(f"XMP changed during the scan: {target}")
    return {"size": info.st_size, "sha256": digest}


class SidecarTracker:
    """Select the lowest asset record name seen for each output path in this run."""

    def __init__(
        self,
        logger: logging.Logger,
        dry_run: bool,
        *,
        prune: PruneSnapshot | None = None,
        auto_delete: AutoDeleteManifest | None = None,
    ) -> None:
        self.logger = logger
        self.dry_run = dry_run
        self.prune = prune
        self.auto_delete = auto_delete
        self._seen: dict[str, Sidecar] = {}
        self._conflicts: set[str] = set()
        self.failed_writes: set[str] = set()
        self._deleted_exports: set[str] = set()
        self.cleanup_owners: dict[str, set[str]] = {}

    def add(
        self,
        path: str,
        master_id: str,
        record: dict[str, Any],
        size: AssetVersionSize,
        *,
        keep_existing: bool = False,
    ) -> tuple[str, bytes] | None:
        """Return the original owner and bytes to install now, or None to leave the file alone."""
        target = Path(path + ".xmp")
        content = None
        if path not in self.failed_writes:
            try:
                content = render_xmp(record, size)
            except Exception as error:
                self.write_failed(path)
                self.logger.warning("Could not render XMP sidecar %s: %s", target, error)
        try:
            previous = self._seen.get(path)
            info, link = _sidecar_stat(target) if previous is None else (None, previous.link)
            # A failed render still references this path. A previous dispute
            # also needs resolving after the extra hard link is removed.
            inherit = (
                content is None
                or (
                    (self.auto_delete is not None or keep_existing)
                    and link is not None
                    and not target.is_symlink()
                )
                or (
                    self.auto_delete is not None
                    and info is not None
                    and master_id in self.auto_delete.protected_ids
                )
            )
            tracked = None
            known = True
            # Check both inventories even if one reports conflicting fingerprints.
            try:
                if self.prune is not None and (inherit or (info is not None and not keep_existing)):
                    tracked = self.prune.tracked_sidecar(master_id, target, inherit=inherit)
            finally:
                if inherit and self.auto_delete is not None:
                    known = self.auto_delete.inherit_sidecar(master_id, target)
            if content is None:
                return None
            if not known and tracked is not None:
                # Only pruning may know the link on the first auto-delete run.
                keep_existing = True
            name = record.get("recordName")
            if not isinstance(name, str) or not name:
                raise ValueError("missing asset record name")
            digest = hashlib.sha256(content).digest()
            if previous is None:
                # A stale pruning fingerprint schedules an update without blocking the export.
                if not keep_existing and tracked is not None and digest.hex() != tracked["sha256"]:
                    self.cleanup_owners[path] = {master_id}
                simulated_creation = (
                    self.dry_run and link is None and (info is None or not info.st_size)
                )
                self._seen[path] = Sidecar(
                    master_id, name, digest, keep_existing, link, simulated_creation
                )
                if keep_existing and not known:
                    # Only pruning knows this link. Check it before auto-delete can adopt it.
                    if info is None or not info.st_size:
                        raise InvalidXMPError("linked XMP sidecar has a missing or empty target")
                    _read_xmp_toolkit(target)
                return None if keep_existing else (master_id, content)

            if not previous.protected and (
                previous.master_id != master_id or previous.digest != digest
            ):
                self.cleanup_owners.setdefault(path, {previous.master_id}).add(master_id)
            if previous.digest != digest and path not in self._conflicts:
                self._conflicts.add(path)
                if previous.record_name == name:
                    # Two albums can list different revisions of the same asset.
                    # Refresh an unchanged export, but defer deletion until a stable run.
                    self.logger.warning("XMP metadata changed during this run for %s", target)
                elif previous.protected:
                    self.logger.warning("Conflicting XMP metadata: keeping existing %s", target)
                else:
                    self.logger.warning(
                        "Conflicting XMP metadata for %s: using the lowest asset record name",
                        target,
                    )
            if previous.protected or previous.record_name < name:
                return None
            if previous.digest == digest:
                # The lowest name still wins when an identical export must be restored.
                if name < previous.record_name:
                    self._seen[path] = previous._replace(record_name=name)
                if not self.dry_run:
                    info, link = _sidecar_stat(target)
                    if info is None and link is None and previous.link is None:
                        # The earlier export vanished after a refused deletion or retry.
                        return previous.master_id, content
                    verified_fingerprint(target, previous)
                return None
            if not self.dry_run:
                verified_fingerprint(target, previous)
            self._seen[path] = previous._replace(record_name=name, digest=digest)
            return previous.master_id, content
        except (OSError, ValueError) as error:
            self.write_failed(path)
            self.logger.warning("Could not prepare XMP sidecar %s: %s", target, error)
            return None

    def write_failed(self, path: str) -> None:
        self.failed_writes.add(path)

    def verified_writer(self, path: str) -> tuple[str, FileRecord]:
        """Return the writer and the exact fingerprint that passed verification."""
        writer = self._seen[path]
        if path in self.failed_writes:
            raise ValueError("XMP write failed during the scan")
        return writer.master_id, verified_fingerprint(Path(path + ".xmp"), writer)

    def can_delete(self, paths: tuple[str, ...]) -> bool:
        """A deliberately preserved sidecar is not a failed write."""
        media = (p.removesuffix(".xmp") for p in paths if p.endswith(".xmp"))
        for path in media:
            if path in self._conflicts or path in self.failed_writes:
                return False
            previous = self._seen.get(path)
            if previous is None:
                continue
            target = Path(path + ".xmp")
            try:
                if self.dry_run or (previous.protected and path not in self._deleted_exports):
                    # Third-party edits are allowed, but the file must still be readable.
                    info, link = _sidecar_stat(target)
                    if info is None or not info.st_size:
                        if previous.simulated_creation and link is None:
                            continue
                        if info is None and link is None:
                            raise ValueError("missing XMP sidecar")
                        raise InvalidXMPError("missing or empty XMP sidecar")
                    toolkit = _read_xmp_toolkit(target)
                    if toolkit and toolkit.startswith("icloudpd"):
                        # A restore can replace a third-party file with an older export.
                        if previous.protected:
                            verified_fingerprint(target, previous)
                    elif self.dry_run:
                        self.preserve(path)
                else:
                    verified_fingerprint(target, previous)
            except (OSError, ValueError) as error:
                self.write_failed(path)
                self.logger.warning(
                    "Cannot verify XMP sidecar %s before iCloud deletion: %s", target, error
                )
                return False
        return True

    def preserve(self, path: str) -> None:
        """A skipped write must not be mistaken for an icloudpd-owned refresh."""
        self._seen[path] = self._seen[path]._replace(protected=True)
        self.cleanup_owners.pop(path, None)

    def protect_deleted(self, paths: tuple[str, ...]) -> None:
        """A later entry must not replace the only metadata left for a deleted item."""
        for path in paths:
            if path.endswith(".xmp"):
                media = path.removesuffix(".xmp")
                if not self._seen[media].protected:
                    self._deleted_exports.add(media)
                self.preserve(media)


def generate_xmp_file(
    logger: logging.Logger,
    download_path: str,
    asset_record: dict[str, Any] | bytes,
    dry_run: bool,
    version_size: AssetVersionSize,
    write_content: Callable[[bytes], bool] | None = None,
) -> bytes | None:
    """Return the bytes written or None for a skipped write. Fail on unreadable XMPs."""
    sidecar_path: str = download_path + ".xmp"
    info, link = _sidecar_stat(Path(sidecar_path))
    if link is not None and (info is None or not info.st_size):
        raise InvalidXMPError("linked XMP sidecar has a missing or empty target")

    if info is not None and info.st_size != 0:
        xmptk_value = _read_xmp_toolkit(Path(sidecar_path))
        if not xmptk_value or not xmptk_value.startswith("icloudpd"):
            logger.info(f"Not overwriting XMP file {sidecar_path} created by {xmptk_value}")
            return None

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

    if dry_run:
        return None

    if isinstance(asset_record, bytes):
        content = asset_record
    else:
        try:
            content = render_xmp(asset_record, version_size)
        except Exception as error:
            logger.warning("Could not write XMP sidecar %s: %s", sidecar_path, error)
            return None

    # Let the caller distinguish an actual I/O failure from a preserved sidecar.
    if write_content is None:
        Path(sidecar_path).write_bytes(content)
    elif not write_content(content):
        return None
    return content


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
        # Epoch plus timedelta like PhotoAsset.asset_date: fromtimestamp raises OSError on
        # Windows for dates before 1970. An unusable date is left out, like a missing one
        try:
            create_date = (
                datetime(1970, 1, 1, tzinfo=UTC)
                + timedelta(milliseconds=int(asset_record["fields"]["assetDate"]["value"]))
            ).astimezone(timezone(timedelta(seconds=timezone_offset)))
        except (TypeError, ValueError, OverflowError):
            create_date = None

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

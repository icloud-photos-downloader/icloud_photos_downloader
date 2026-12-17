"""Generate XMP sidecar file from photo asset record"""

from __future__ import annotations

import base64
import json
import logging
import os
import plistlib
import zlib
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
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


class Sidecar(NamedTuple):
    master_id: str
    record_name: str
    metadata: XMPMetadata
    size: AssetVersionSize


class SidecarBatch:
    """Resolve all candidates for a final path before the first write, even across pages."""

    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self.candidates: dict[str, Sidecar] = {}
        self.conflicts: set[str] = set()
        self.shared_masters: dict[str, set[str]] = {}
        self.invalid: set[str] = set()

    def add(
        self, path: str, master_id: str, record: dict[str, Any], size: AssetVersionSize
    ) -> None:
        if path in self.invalid:
            return
        try:
            # Keep only exported metadata, never the full asset, master or signed URLs.
            name = record.get("recordName")
            if not isinstance(name, str) or not name:
                raise ValueError("missing asset record name")
            candidate = Sidecar(master_id, name, metadata_for_version(record, size), size)
            previous = self.candidates.get(path)
            if previous is not None:
                if previous.master_id != master_id:
                    self.shared_masters.setdefault(path, {previous.master_id}).add(master_id)
                if previous.record_name == candidate.record_name:
                    return
                # Only compare rendered documents on collisions. Some fields are omitted
                # or normalized during serialization (e.g. invalid XML characters).
                if path not in self.conflicts and ElementTree.tostring(
                    generate_xml(previous.metadata)
                ) != ElementTree.tostring(generate_xml(candidate.metadata)):
                    self.conflicts.add(path)
                if previous.record_name < candidate.record_name:
                    return
            self.candidates[path] = candidate
        except Exception as error:
            self.invalid.add(path)
            self.candidates.pop(path, None)
            self.logger.warning("Could not prepare XMP sidecar %s.xmp: %s", path, error)

    def selected(self) -> Iterator[tuple[str, Sidecar]]:
        for path, candidate in self.candidates.items():
            if path in self.conflicts:
                if os.path.lexists(path + ".xmp"):
                    self.logger.warning("Conflicting XMP metadata: keeping existing %s.xmp", path)
                    continue
                self.logger.warning(
                    "Conflicting XMP metadata for %s.xmp: using the lowest asset record name", path
                )
            yield path, candidate
        self.candidates.clear()


def generate_xmp_file(
    logger: logging.Logger,
    download_path: str,
    asset_record: dict[str, Any] | XMPMetadata,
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
            xmp_metadata = (
                asset_record
                if isinstance(asset_record, XMPMetadata)
                else metadata_for_version(asset_record, version_size)
            )
            xml_doc: ElementTree.Element = generate_xml(xmp_metadata)
            if not dry_run:
                # Write the XML to the file
                content: bytes = ElementTree.tostring(
                    xml_doc, encoding="utf-8", xml_declaration=True
                )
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

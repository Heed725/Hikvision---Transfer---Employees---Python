#!/usr/bin/env python3
"""Copy one employee and credentials from one Hikvision terminal to many terminals.

All examples use fictional people and documentation-only IP addresses.

The program uses HTTP Digest authentication and never stores passwords.
Run only on devices you are authorised to administer.
"""

import argparse
import getpass
import json
import sys
import time
import uuid
from email.parser import BytesParser
from email.policy import default

import requests
from requests.auth import HTTPDigestAuth


class ISAPIError(RuntimeError):
    pass


class Device:
    def __init__(self, base_url, username, password, timeout=30):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.auth = HTTPDigestAuth(username, password)

    def request(self, method, path, expected=(200,), **kwargs):
        response = self.session.request(
            method, self.base + path, timeout=self.timeout, **kwargs
        )
        if response.status_code not in expected:
            body = response.text[:1000].replace("\n", " ")
            raise ISAPIError(
                f"{method} {self.base}{path} -> HTTP {response.status_code}: {body}"
            )
        return response

    def check(self):
        r = self.request("GET", "/ISAPI/System/deviceInfo")
        print(f"Connected to {self.base} ({len(r.content)} bytes device information)")


def multipart_parts(response):
    """Return parsed parts from an ISAPI multipart response."""
    content_type = response.headers.get("Content-Type", "")
    if "multipart/" not in content_type.lower():
        return []
    message = BytesParser(policy=default).parsebytes(
        b"Content-Type: " + content_type.encode("latin1") + b"\r\n\r\n" + response.content
    )
    return list(message.iter_parts())


def find_values(obj, wanted_keys):
    """Yield values for selected keys anywhere in a JSON response."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() in wanted_keys:
                yield value
            yield from find_values(value, wanted_keys)
    elif isinstance(obj, list):
        for value in obj:
            yield from find_values(value, wanted_keys)


def jpeg_from_bytes(data):
    """Extract a JPEG embedded in a non-standard Hikvision multipart body."""
    start = data.find(b"\xff\xd8\xff")
    if start < 0:
        return None
    end = data.find(b"\xff\xd9", start + 3)
    return data[start : end + 2] if end >= 0 else None


def extract_face(source, employee_no):
    payload = {
        "searchResultPosition": 0,
        "maxResults": 10,
        "faceLibType": "blackFD",
        "FDID": "1",
        "FPID": employee_no,
    }
    r = source.request(
        "POST",
        "/ISAPI/Intelligent/FDLib/FDSearch?format=json",
        json=payload,
        headers={"Accept": "multipart/form-data, application/json"},
    )

    parts = multipart_parts(r)
    if parts:
        image = None
        metadata = {}
        for part in parts:
            data = part.get_payload(decode=True) or b""
            ctype = part.get_content_type().lower()
            if ctype == "application/json":
                try:
                    metadata = json.loads(data.decode("utf-8"))
                except Exception:
                    pass
            elif ctype.startswith("image/") or data.startswith((b"\xff\xd8\xff", b"\x89PNG")):
                image = data
        if image:
            return image, metadata

    # Older firmware sometimes labels JPEG data as application/octet-stream or
    # returns a malformed multipart body which standard MIME parsers reject.
    embedded_jpeg = jpeg_from_bytes(r.content)
    if embedded_jpeg:
        return embedded_jpeg, {}

    # Some firmware returns JSON containing a picture URL instead of multipart bytes.
    try:
        data = r.json()
    except Exception as exc:
        raise ISAPIError("Face search succeeded but no face image was returned") from exc
    url_keys = {"faceurl", "picurl", "pictureurl", "imageurl", "url"}
    for url in find_values(data, url_keys):
        if url:
            if not isinstance(url, str):
                continue
            if url.startswith("http://") or url.startswith("https://"):
                rr = source.session.get(url, timeout=source.timeout)
            else:
                rr = source.request("GET", url)
            if rr.ok and jpeg_from_bytes(rr.content):
                return rr.content, data
    matches = list(find_values(data, {"matchlist"}))
    model_only = any(True for _ in find_values(data, {"modeldata"}))
    detail = "source returned face feature/model data but not the original JPEG" if model_only else "source returned no JPEG or face-picture URL"
    raise ISAPIError(
        f"No transferable face image found for employee {employee_no}: {detail}. "
        "The face must be enrolled again on the destination if this firmware does not export original face pictures."
    )


def apply_face(destination, employee_no, image):
    record = {
        "faceLibType": "blackFD",
        "FDID": "1",
        "FPID": employee_no,
    }
    files = {
        "FaceDataRecord": (None, json.dumps(record), "application/json"),
        "FaceImage": (f"{employee_no}.jpg", image, "image/jpeg"),
    }
    # FaceDataRecord adds a missing face. If it already exists, FDModify updates it.
    try:
        return destination.request(
            "POST", "/ISAPI/Intelligent/FDLib/FaceDataRecord?format=json", files=files
        )
    except ISAPIError as first_error:
        files = {
            "FaceDataRecord": (None, json.dumps(record), "application/json"),
            "FaceImage": (f"{employee_no}.jpg", image, "image/jpeg"),
        }
        try:
            return destination.request(
                "PUT", "/ISAPI/Intelligent/FDLib/FDModify?format=json", files=files
            )
        except ISAPIError:
            raise first_error


def extract_person(source, employee_no):
    condition = {
        "UserInfoSearchCond": {
            "searchID": uuid.uuid4().hex,
            "searchResultPosition": 0,
            "maxResults": 10,
            "EmployeeNoList": [{"employeeNo": employee_no}],
        }
    }
    r = source.request(
        "POST", "/ISAPI/AccessControl/UserInfo/Search?format=json", json=condition
    )
    data = r.json().get("UserInfoSearch", r.json())
    users = data.get("UserInfo") or []
    for user in users:
        if str(user.get("employeeNo")) == str(employee_no):
            return user
    raise ISAPIError(f"Employee {employee_no} was not returned by the source device")


def apply_person(destination, person):
    # Remove status/count fields which some firmware returns but refuses on write.
    readonly = {
        "numOfCard", "numOfFace", "numOfFP", "totalStatus", "cardNo",
        "faceURL", "fingerPrintID", "employeeNoString",
    }
    clean = {key: value for key, value in person.items() if key not in readonly}
    payload = {"UserInfo": clean}
    try:
        return destination.request(
            "PUT", "/ISAPI/AccessControl/UserInfo/SetUp?format=json", json=payload
        )
    except ISAPIError:
        try:
            return destination.request(
                "POST", "/ISAPI/AccessControl/UserInfo/Record?format=json", json=payload
            )
        except ISAPIError as add_error:
            # If already present, older firmware updates through Modify.
            try:
                return destination.request(
                    "PUT", "/ISAPI/AccessControl/UserInfo/Modify?format=json", json=payload
                )
            except ISAPIError:
                raise add_error


def extract_cards(source, employee_no):
    condition = {
        "CardInfoSearchCond": {
            "searchID": uuid.uuid4().hex,
            "searchResultPosition": 0,
            "maxResults": 20,
            "EmployeeNoList": [{"employeeNo": employee_no}],
        }
    }
    r = source.request(
        "POST", "/ISAPI/AccessControl/CardInfo/Search?format=json", json=condition
    )
    data = r.json().get("CardInfoSearch", r.json())
    return [
        card for card in (data.get("CardInfo") or [])
        if str(card.get("employeeNo")) == str(employee_no)
    ]


def apply_card(destination, card):
    readonly = {"totalStatus", "deleteCard"}
    clean = {key: value for key, value in card.items() if key not in readonly}
    payload = {"CardInfo": clean}
    try:
        return destination.request(
            "POST", "/ISAPI/AccessControl/CardInfo/Record?format=json", json=payload
        )
    except ISAPIError as add_error:
        try:
            return destination.request(
                "PUT", "/ISAPI/AccessControl/CardInfo/Modify?format=json", json=payload
            )
        except ISAPIError:
            raise add_error


def extract_fingerprints(source, employee_no):
    search_id = uuid.uuid4().hex
    condition = {
        "FingerPrintCond": {
            "searchID": search_id,
            "employeeNo": employee_no,
        }
    }
    found = []
    # Firmware returns one page/record at a time; repeat until status is NoFP.
    for _ in range(20):
        r = source.request(
            "POST",
            "/ISAPI/AccessControl/FingerPrintUpload?format=json",
            json=condition,
        )
        data = r.json()
        info = data.get("FingerPrintInfo", data)
        records = info.get("FingerPrintList") or []
        for record in records:
            if record.get("fingerData"):
                found.append(record)
        if str(info.get("status", "")).lower() in {"nofp", "nomore", "finished"}:
            break
        if not records:
            break
    return found


def apply_fingerprint(destination, employee_no, fingerprint):
    cfg = {
        "FingerPrintCfg": {
            "employeeNo": employee_no,
            "enableCardReader": [int(fingerprint.get("cardReaderNo", 1))],
            "fingerPrintID": int(fingerprint.get("fingerPrintID", 1)),
            "fingerType": fingerprint.get("fingerType", "normalFP"),
            "fingerData": fingerprint["fingerData"],
        }
    }
    if fingerprint.get("leaderFP") is not None:
        cfg["FingerPrintCfg"]["leaderFP"] = fingerprint["leaderFP"]

    # SetUp is an upsert where supported. Older firmware uses FingerPrintDownload.
    try:
        return destination.request(
            "POST", "/ISAPI/AccessControl/FingerPrint/SetUp?format=json", json=cfg
        )
    except ISAPIError:
        return destination.request(
            "POST", "/ISAPI/AccessControl/FingerPrintDownload?format=json", json=cfg
        )


def fingerprint_count(device, employee_no):
    r = device.request(
        "GET", f"/ISAPI/AccessControl/FingerPrint/Count?format=json&employeeNo={employee_no}"
    )
    data = r.json()
    obj = data.get("FingerPrintCount", data.get("FingerPrintCountList", data))
    return obj.get("numberOfFP", obj.get("count", "unknown")) if isinstance(obj, dict) else obj


def verify_fingerprints(device, employee_no):
    """Verify with Count when supported, otherwise search fingerprint records."""
    try:
        return str(fingerprint_count(device, employee_no))
    except ISAPIError as exc:
        if "HTTP 404" not in str(exc) and "notSupport" not in str(exc):
            raise
        records = extract_fingerprints(device, employee_no)
        return str(len(records)) if records else "not available (destination rejected Count)"


def main():
    parser = argparse.ArgumentParser(description="Transfer Hikvision face and fingerprint credentials")
    parser.add_argument("--employee", default="1001")
    parser.add_argument("--source", default="http://192.0.2.10:8080")
    parser.add_argument(
        "--destination", action="append", dest="destinations",
        help="Destination base URL; repeat this option for multiple devices",
    )
    parser.add_argument("--source-user", default="admin")
    parser.add_argument("--destination-user", default="admin")
    parser.add_argument("--skip-person", action="store_true")
    parser.add_argument("--skip-card", action="store_true")
    parser.add_argument("--skip-face", action="store_true")
    parser.add_argument("--skip-fingerprint", action="store_true")
    args = parser.parse_args()

    destinations = args.destinations or [
        "http://192.0.2.21:8080",
        "http://192.0.2.22:8080",
        "http://198.51.100.31:8080",
        "http://203.0.113.41:8080",
    ]

    source_password = getpass.getpass("Source device password: ")
    source = Device(args.source, args.source_user, source_password)
    source.check()

    print(f"Reading employee {args.employee} credentials from the source once...")
    person = None
    cards = []
    face = None
    fingerprints = []
    source_warnings = []
    try:
        person = extract_person(source, args.employee)
        print(f"SOURCE EMPLOYEE: {person.get('name', '')} ({args.employee})")
    except Exception as exc:
        print(f"SOURCE EMPLOYEE: FAILED - {exc}")
        return 1
    if not args.skip_card:
        try:
            cards = extract_cards(source, args.employee)
            print(f"SOURCE CARD: found {len(cards)}")
        except Exception as exc:
            source_warnings.append("card")
            print(f"SOURCE CARD: FAILED - {exc}")
    if not args.skip_face:
        try:
            face, _ = extract_face(source, args.employee)
            print(f"SOURCE FACE: found transferable image ({len(face)} bytes)")
        except Exception as exc:
            source_warnings.append("face")
            print(f"SOURCE FACE: NOT TRANSFERABLE - {exc}")
    if not args.skip_fingerprint:
        try:
            fingerprints = extract_fingerprints(source, args.employee)
            print(f"SOURCE FINGERPRINT: found {len(fingerprints)} template(s)")
        except Exception as exc:
            source_warnings.append("fingerprint")
            print(f"SOURCE FINGERPRINT: FAILED - {exc}")

    results = []
    for number, destination_url in enumerate(destinations, 1):
        print("\n" + "=" * 72)
        print(f"DESTINATION {number}/{len(destinations)}: {destination_url}")
        destination_password = getpass.getpass(f"Admin password for {destination_url}: ")
        destination = Device(
            destination_url, args.destination_user, destination_password
        )
        failures = []
        try:
            destination.check()
        except Exception as exc:
            print(f"CONNECTION: FAILED - {exc}")
            results.append((destination_url, "connection failed"))
            continue

        if not args.skip_person:
            try:
                apply_person(destination, person)
                print("EMPLOYEE: created or updated successfully")
            except Exception as exc:
                print(f"EMPLOYEE: FAILED - {exc}")
                results.append((destination_url, "employee failed"))
                continue

        if not args.skip_card and "card" not in source_warnings:
            try:
                for card in cards:
                    apply_card(destination, card)
                print(f"CARD: added or updated {len(cards)} card(s)")
            except Exception as exc:
                failures.append("card")
                print(f"CARD: FAILED - {exc}")

        if not args.skip_face:
            if face is None:
                failures.append("face unavailable from source")
                print("FACE: SKIPPED - source did not export an original face image")
            else:
                try:
                    apply_face(destination, args.employee, face)
                    print("FACE: added or updated successfully")
                except Exception as exc:
                    failures.append("face")
                    print(f"FACE: FAILED - {exc}")

        if not args.skip_fingerprint:
            if not fingerprints:
                failures.append("fingerprint unavailable from source")
                print("FINGERPRINT: SKIPPED - source returned no template")
            else:
                try:
                    for fp in fingerprints:
                        apply_fingerprint(destination, args.employee, fp)
                    print(f"FINGERPRINT: destination accepted {len(fingerprints)} template(s)")
                    time.sleep(1)
                    print(f"FINGERPRINT: verification result={verify_fingerprints(destination, args.employee)}")
                except Exception as exc:
                    failures.append("fingerprint")
                    print(f"FINGERPRINT: FAILED - {exc}")

        status = "complete" if not failures else "incomplete: " + ", ".join(failures)
        results.append((destination_url, status))

    print("\n" + "=" * 72)
    print(f"FINAL RESULTS FOR EMPLOYEE {args.employee} ({person.get('name', '')})")
    for destination_url, status in results:
        print(f"{destination_url}: {status}")
    print("Refresh each destination's People Management page and search the employee ID.")
    return 0 if results and all(status == "complete" for _, status in results) else 1


if __name__ == "__main__":
    sys.exit(main())

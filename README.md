# Hikvision Employee Transfer with Python

This project demonstrates how an authorised administrator can copy one employee record and supported credentials from one Hikvision access-control terminal to multiple Hikvision terminals using ISAPI.

The script follows this order for every destination:

1. Connect using HTTP Digest authentication.
2. Create the employee when missing, or update the matching employee ID when it already exists.
3. Add or update the employee's card.
4. Add or update an exportable face image.
5. Add or update fingerprint templates.
6. Print an independent result for every destination so one unavailable device does not stop the others.

## Privacy and safety

The repository contains no real employee names, production IP addresses, or passwords. The sample person is fictional:

- Name: Alex Example
- Employee ID: `1001`
- Source: `192.0.2.10`
- Destinations: addresses from the documentation-only ranges `192.0.2.0/24`, `198.51.100.0/24`, and `203.0.113.0/24`

Passwords are requested interactively and are never written to the script. Use this project only with devices and biometric records you are authorised to administer. Treat exported face and fingerprint data as sensitive personal data.

## Requirements

- Windows, Linux, or macOS
- Python 3.9 or newer
- Network access to each terminal
- Administrator credentials on the source and destinations
- Compatible Hikvision firmware with the required ISAPI endpoints

Install the dependency:

```bash
python -m pip install -r requirements.txt
```

On Windows, `py` may be used instead:

```cmd
py -m pip install -r requirements.txt
```

## Run with the safe examples

```cmd
py hikvision_multi_transfer.py
```

These example IPs are not real devices, so the command is only illustrative.

## Run with your authorised devices

Supply the employee ID, source URL, and repeat `--destination` for every target:

```cmd
py hikvision_multi_transfer.py ^
  --employee 1001 ^
  --source http://192.0.2.10:8080 ^
  --destination http://192.0.2.21:8080 ^
  --destination http://192.0.2.22:8080
```

PowerShell or Linux/macOS users can run the command on one line:

```bash
python hikvision_multi_transfer.py --employee 1001 --source http://192.0.2.10:8080 --destination http://192.0.2.21:8080 --destination http://192.0.2.22:8080
```

The program asks for the source password once and then asks for each destination password. Nothing appears while you type a password; that is normal terminal behaviour.

## Useful options

| Option | Purpose |
|---|---|
| `--employee ID` | Employee ID to copy |
| `--source URL` | Source device base URL |
| `--destination URL` | Destination URL; repeat for multiple devices |
| `--source-user USER` | Source username; default is `admin` |
| `--destination-user USER` | Destination username; default is `admin` |
| `--skip-person` | Do not create or update the employee profile |
| `--skip-card` | Do not transfer cards |
| `--skip-face` | Do not transfer the face |
| `--skip-fingerprint` | Do not transfer fingerprints |

Example: transfer the employee and card but skip biometrics:

```cmd
py hikvision_multi_transfer.py --employee 1001 --source http://192.0.2.10:8080 --destination http://192.0.2.21:8080 --skip-face --skip-fingerprint
```

## How existing and missing employees are handled

- Missing employee: the script creates the person before adding credentials.
- Existing employee with the same ID: the script updates that record and applies credentials to it.
- Existing card, face, or fingerprint: supported firmware updates or overwrites the matching credential.
- Failed destination: the error is reported and the script continues to the next destination.

## Face transfer limitation

Some Hikvision firmware returns only an internal face model rather than the original JPEG. That model cannot be uploaded as a normal face photograph. In that situation the script reports that the face is not transferable; register the person's face directly on the destination terminal. Other credentials can still transfer.

## Fingerprint verification limitation

Some firmware accepts fingerprint upload but does not support the `/FingerPrint/Count` endpoint. The script then tries fingerprint search. If both verification methods are unavailable, confirm the fingerprint count in the destination's People Management page.

## Common messages

### `HTTP 401` or `Unauthorized`

Check the username and password and confirm that the account has administrator permission.

### `HTTP 404`, `Invalid Operation`, or `notSupport`

The terminal firmware does not support that particular ISAPI endpoint. Compare both device models and firmware versions, then enrol the unsupported credential directly on the destination.

### `No transferable face image found`

The source did not export an original JPEG. Register the face directly on the destination.

### Connection timeout

Confirm the IP, port, firewall/NAT configuration, and whether the device web interface opens from the same computer.

## Important behaviour

The script reads from the source and writes copies to destinations. It does not call employee, face, card, or fingerprint deletion endpoints on the source.

Hikvision endpoint availability and payload details vary by model and firmware. Test with one authorised employee and one non-production destination before a larger rollout.

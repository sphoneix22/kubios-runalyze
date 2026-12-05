# Manual tests — kubios-runalyze

This document contains the manual checks that cannot be automated: a real Android phone with the Kubios HRV app, and the real Runalyze Free account. The automated suite is offline and must never require a phone, ADB, a token, or network access.

Guided run: `bash scripts/manual-acceptance.sh` walks through the device and
Runalyze checks, uses temporary CSV/state files and writes a sanitized result
block without the serial, token or health values.

Run these checks:

- before declaring the implementation finished;
- after every Kubios or Android update;
- for the field checks in section A, before relying on the CSV/Runalyze assumptions;

Record the outcome of every check. Do **not** record the device serial, the Runalyze token, account details, or personal health values in the results. Use the device model, Android version, Kubios version, date, timezone, and Platform-Tools version instead.

Suggested record header:

```text
Date:
Tester:
Desktop OS / Python:
Platform-Tools version:
Phone model:
Android version:
Kubios version (versionName / versionCode):
Phone timezone:
Result summary:
```

## Specification coverage

This document covers the manual checks required by specification § 10.6 and the
three blocking checks of § 12:

| Specification area | Checks |
|---|---|
| § 10.6 transport: pairing, mDNS, port changes, `--serial`, `last_device`, USB, multiple devices, unauthorized/offline, `adb devices -l`, OEM input | B1.0–B1.10 |
| § 10.6 screen and app: wake, keyguard, cold start, foreground package, missing app, logged version | B2.1–B2.6 |
| § 10.6 filter and history: daily filter, restore, `--all-measurements`, long history, bottom/stability, reduced viewport, detail scroll, edge nodes, mixed locale, buttons without text | B3.1–B3.8 |
| § 10.6 reading: all fields, optional `unread_fields`, mood selected/empty, precision/category cleanup, chronological age, PNS/SNS, Home `00 bpm`, no OCR | B4.1–B4.9 |
| § 10.6 time: phone clock/zone before and after, timezone change, desktop skew, midnight, date/zone change during the scan | B5.1–B5.5 |
| § 10.6 accepted limits: short history and Windows/macOS acceptance | B6.1–B6.2 |
| § 10.6 Runalyze: token, preparation, smoke, UI, duplicates, same-day HR experiment, cleanup | C1.1–C7 |
| § 12 blocking checks: mood text, timezone change, HR same day/different hour | A1, A2, A3 |

---

## A. Specification field checks

These checks validate the assumptions behind the specification. A1 and A2 were executed on **2 December 2026** and passed; A3 showed that Runalyze does not deduplicate resting heart rate by date alone, which led to the documented local-state risk (option A in the specification). Re-run A1 and A2 when the phone, Kubios, or Runalyze changes; run A3 as a regression check before relying on the HR recovery behavior.

If A1 or A2 fails, do not close the final-spec ticket: reopen ticket 04 (CSV) or 05 (date/time) with the evidence. If A3 shows a stricter server than observed, record it and update the specification.

### A1. Mood text represents the selected face

**Why:** the CSV schema exports `mood_text` and no `mood_face`. The text next to `MOOD:` must be a reliable representation of the selected face, and an empty text must mean “no face selected”.

**Prerequisites:**

- Kubios is installed and logged in.
- At least one measurement with a selected mood is available. If possible, create measurements selecting each of the five faces.

**Steps:**

1. Open `History → Readiness` and open a measurement with a selected mood.
2. Scroll the detail to the bottom until `MOOD:` and the five faces are visible.
3. Capture a dump (`uiautomator dump`) and a screenshot.
4. Record the exact text next to `MOOD:` and which face appears selected in the screenshot.
5. Repeat for every face that can be selected. If possible, cover all five faces.
6. Open a measurement with no face selected and record the text next to `MOOD:`.

**Expected:**

- Every selected face has a non-empty text next to `MOOD:`.
- No selection has an empty text next to `MOOD:` (the `MOOD:` label itself is still present).
- Different faces produce different texts where the app's mood labels differ.

**If it fails:**

- If a selected face has no text, or the same text is used for different faces, the text does not represent the mood. The v1 CSV schema cannot include `mood_text`: reopen ticket 04 to remove it or to decide an explicit alternative without OCR.

**Result:**

```text
Face 1: selected / text:
Face 2: selected / text:
Face 3: selected / text:
Face 4: selected / text:
Face 5: selected / text:
No selection: text:
Outcome:
```

### A2. Timezone change preserves the absolute instant

**Why:** the tool assumes Kubios stores an absolute instant and formats History labels in the phone's current timezone. If Kubios stores only local wall time, converting with the current timezone is wrong after a timezone change.

**Prerequisites:**

- A known measurement with a visible label and time (for example, today's measurement at 06:55).
- Permission to change the phone timezone temporarily and restore it.
- Note: the change may affect other apps; restore the timezone immediately after the check.

**Steps:**

1. Record the phone timezone (`getprop persist.sys.timezone`), the current offset (`date +%z`), and the History label of the known measurement (for example, `Today 06:55`).
2. Change the phone timezone temporarily to a zone with a different offset, for example `Europe/London` (usually one hour behind `Europe/Rome` in winter).
3. Force-stop and relaunch Kubios, or otherwise make History redraw the relative labels.
4. Reopen `History → Readiness` and record the label and time of the same measurement.
5. Restore the original timezone and verify the label returns to the original value.
6. Compare the absolute instant implied by the label before and after the change.

**Expected:**

- The local label shifts by the expected offset (for example, `05:55` instead of `06:55` for `Europe/London` when the offset difference is one hour and Rome is on UTC+1).
- The absolute instant remains the same once the new offset is applied.
- The date may change if the shift crosses midnight; record it.

**If it fails:**

- If the label time does not change when the timezone changes, Kubios stores only local wall time. The conversion in section 5 of the specification is wrong; reopen ticket 05.

**Result:**

```text
Original zone / offset:
Original label:
Changed zone / offset:
Changed label:
Restored label:
Absolute instant before:
Absolute instant after:
Outcome:
```

### A3. Heart rate behavior for the same local date with a different hour

**Why:** the Free API documentation says the time is ignored, but the check on **2 December 2026** showed that a second POST with the same local date and a **different hour** returns `201` and creates a second entry. The server does **not** deduplicate resting heart rate by date alone. The tool therefore sends at most one HR per local date using the local state as the only guard. This section is a regression check for that behavior.

**Prerequisites:**

- A real Runalyze token in `RUNALYZE_TOKEN` (or a `0600` token file read by the client). Do not pass the token in argv, do not write it in this document, and do not commit it.
- A past date with no existing heart-rate entry. The check can create **two** entries; clean both up afterwards.
- A dedicated personal token. Never run this against an account you cannot clean up manually.

**Steps:**

1. Pick a past date with no heart-rate entry, for example `2020-01-02`.
2. Run a minimal client that reads the token from the environment and posts twice: first at `06:55`, then at `09:30` on the same date. Do not follow redirects. The token must stay out of argv.

```bash
# Put the token in RUNALYZE_TOKEN first, using your secret store or a private shell.
# Do not paste a real token into a command that gets saved in shell history.
export TEST_DATE='2020-01-02'
python3 - <<'PY'
import json
import os
import urllib.error
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

token = os.environ["RUNALYZE_TOKEN"].strip()
if not token:
    raise SystemExit("RUNALYZE_TOKEN is not set")
date = os.environ["TEST_DATE"].strip()
opener = urllib.request.build_opener(NoRedirect)

def post(value, date_time):
    payload = {"date_time": date_time, "heart_rate": value, "source": "api"}
    request = urllib.request.Request(
        "https://runalyze.com/api/v1/metrics/heartRateRest",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "kubios-runalyze/manual-check",
            "token": token,
        },
        method="POST",
    )
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")

for hour, value in (("06:55", 70), ("09:30", 71)):
    status, body = post(value, f"{date}T{hour}:00Z")
    print(hour, status, body[:300])
PY
```

3. Record both HTTP statuses and response bodies.
4. Open the Runalyze web UI under **Health → Resting heart rate** and count the entries for that date. Record their times and values.
5. Delete **both** entries created by this check from the UI (trash or “Delete multiple”). The Free token cannot `DELETE`.

**Expected (verified 2 December 2026):**

- First POST: `201`.
- Second POST, same date and different hour: `201`, and the UI shows **two** entries for the date.
- This is the documented server behavior, not a pass/fail of the tool. The tool's normal run must send only one HR per local date; if local state is lost and the daily measurement changes, a second entry can be created. This is the accepted risk A in the specification.
- If the second POST returns `422 Duplicate`, the server is stricter than observed; record it and update the spec (§ 7.6 and § 12). The state-loss warning may then be relaxed.

**Result:**

```text
Test date:
First carrier / status:
Second carrier / status:
UI entries after:
Cleanup done:
Server behavior: same as 2 Dec 2026 / stricter / other
```

---

## B. Device checklist

Run with a real phone. Record only model, Android version, Kubios version, date, timezone, and Platform-Tools version.

### B1. Transport

| ID | Check | Steps | Expected |
|---|---|---|---|
| B1.0 | Device listing and states | Connect one phone and run `adb devices -l`, then run the tool with `--verbose`. | `adb` lists the serial in state `device`; the tool logs the same serial and its transport. No `offline`/`unauthorized` device is used. |
| B1.1 | Wireless pairing (one-time) | Remove the pairing, enable Wireless debugging, run `adb pair <ip:port> <code>`, then `adb connect <ip:port>`. | Pairing succeeds; `adb devices -l` shows the device as `device`. |
| B1.2 | Pairing persists after reboot | Reboot the phone; do not pair again; run the tool. | The saved pairing still works, or the tool rediscovers the device via mDNS/`last_device`. |
| B1.3 | mDNS discovery | Keep the phone on the same LAN; run the tool without `--serial`. | The single `_adb-tls-connect._tcp` service is found and connected. |
| B1.4 | Connection port changes | Toggle Wireless debugging off/on; run the tool. | The tool rediscovers the new port; no hardcoded port is used. |
| B1.5 | Explicit serial | Run with `--serial <serial>`. | The specified device is used. |
| B1.6 | `last_device` | After a successful `--send` run, restart the tool without `--serial`. | The saved device is tried and used if reachable; USB is used only if present. |
| B1.7 | USB fallback | Disable wireless; connect USB; run the tool. | The single USB device is used transparently. |
| B1.8 | Multiple devices | Connect two devices; run without `--serial`. | The tool lists serials/models and exits `3`; no automatic choice. |
| B1.9 | Unauthorized/offline | Revoke USB debugging authorization or take the device offline; run. | A specific message and exit `3`. |
| B1.10 | OEM input restrictions | Perform a real tap and swipe through the tool. | The app navigates; if the OEM blocks input injection, record it and try the `uiautomator2` fallback only if needed. |

### B2. Screen and app

| ID | Check | Steps | Expected |
|---|---|---|---|
| B2.1 | Wake | Only when the phone does **not** lock on screen off (screen lock `None` or a long automatic-lock delay), turn the screen off and run. If the phone always locks, mark this N/A and rely on B2.2. | The tool wakes the screen and continues. |
| B2.2 | Keyguard | Lock the phone; run the tool. | The tool stops with a request to unlock (`3`); no bypass. |
| B2.3 | Cold start | Force-stop Kubios; run the tool. | The tool starts Kubios from zero and reaches History → Readiness. |
| B2.4 | Package foreground | Bring another app to the foreground after launch; run. | The tool detects the wrong foreground package and stops (`3`). |
| B2.5 | App missing/not launchable | Disable or uninstall Kubios; run. | Actionable message and exit `3`. |
| B2.6 | Version logged | Run with `--verbose`. | `versionName`/`versionCode` appear in the log. |

### B3. Filter and history

| ID | Check | Steps | Expected |
|---|---|---|---|
| B3.1 | Daily filter active | Ensure `Daily measurements only` is on; run default. | Only daily measurements are read and added. |
| B3.2 | Filter turned on and restored | Turn the filter off; run default. | The tool turns it on, reads, and restores it off at the end. |
| B3.3 | `--all-measurements` | Run with `--all-measurements`. | Daily pass, then filter off and full scan; extra measurements are added. |
| B3.4 | Long history | Use a longer history if available, or a reduced viewport (`wm size 720x800`); scroll to the bottom. | Rows are accumulated across dumps; the scan stops when stable or at the bottom. |
| B3.5 | Detail scroll | Open a measurement and scroll to the bottom. | `LF/HF ratio`, `MEASUREMENT QUALITY`, and `MOOD` are read; no OCR. |
| B3.6 | Edge nodes | Use a reduced viewport so fields are partially visible at the edges. | Partially visible fields are parsed when their text is in the dump; no crash. |
| B3.7 | Mixed locale | Observe the Italian back button and English bottom bar. | Selectors do not depend on language; navigation works. |
| B3.8 | Buttons without text | Use the info/menu buttons in the header. | The tool does not rely on them. |

### B4. Reading

| ID | Check | Steps | Expected |
|---|---|---|---|
| B4.1 | All fields | Open a complete measurement. | All fields of the specification's table are read with the displayed precision. |
| B4.2 | Optional missing | If the app omits an optional field, open that measurement. | `unread_fields` lists the missing optional columns; the row is still written. |
| B4.3 | Mood selected | Open a measurement with a selected face. | `mood_text` contains the displayed text (see A1). |
| B4.4 | Mood empty | Open a measurement with no face selected. | `mood_text` is empty; `MOOD:` is present. |
| B4.5 | Chronological age unset | Open a measurement showing `-` / `Set your chronol. age`. | `chronological_age_years` is empty; it is not `unread_fields`. |
| B4.6 | PNS/SNS zero | Open a measurement with the PNS/SNS bars. | The bubble values are exported; the `0` reference is not. |
| B4.7 | Home `00 bpm` | Observe the Home screen. | The live `00 bpm` is never used as resting HR. |
| B4.8 | Category cleanup | Observe a History row ending with ` /`. | The CSV category has no trailing slash or space. |
| B4.9 | No OCR | Inspect the CSV for the mood and numeric fields. | Values come from text nodes; no image classification is used. |

### B5. Time

| ID | Check | Steps | Expected |
|---|---|---|---|
| B5.1 | Phone time and zone read | Run with `--verbose`. | The log shows the phone time and IANA zone before and after the scan. |
| B5.2 | Timezone change | Follow section A2. | The label shifts by the offset; the absolute instant is unchanged. |
| B5.3 | Desktop clock skew | Set the desktop clock more than 5 minutes off; run. | A warning only; no correction; the phone remains the source. |
| B5.4 | Midnight measurement | If a measurement exists near midnight, read it. | `measured_at` uses the local date; HRV uses the true UTC instant; HR uses the local carrier with `Z`. |
| B5.5 | Date/zone change during scan | Change the date or timezone during the scan. | The tool stops with `3`; no writes. |

### B6. Accepted limits

| ID | Check | Steps | Expected |
|---|---|---|---|
| B6.1 | Short history | The phone has only four measurements. | The long-history and 300-swipe cases are covered by automated fixtures and a reduced viewport; record the limitation. |
| B6.2 | Windows/macOS | Do not run the manual acceptance on Windows/macOS. | Only path resolution is automated; execution acceptance is on Linux. |

### B7. Cases covered only by automated fixtures

These cannot be induced safely or reliably on the real device. Do not try to force them on the phone; the automated suite in the specification covers them.

- Filter restore failure (warning only).
- Filter cannot be turned off with `--all-measurements` (exit `3`).
- Scan over 300 swipes or 15 minutes (exit `3`, no writes).
- Missing core fields in a detail (row not written, problem `5`).
- Corrupt CSV or state, wrong schema, lock contention.
- HTTP error matrix, retries, timeouts, partial success, duplicate detection.
- Token precedence and permission matrix.
- Windows/macOS path resolution.

---

## C. Runalyze checklist

Run at every release candidate. Use a dedicated token; never commit it and never put it in argv. The Free token cannot `GET` or `DELETE`; all cleanup is manual in the web UI.

### C1. Token precondition

| ID | Check | Steps | Expected |
|---|---|---|---|
| C1.1 | Token configured | Put the token in `RUNALYZE_TOKEN` or in a `0600` file. | The tool reads it without printing it. |
| C1.2 | No token in output | Run `--send --verbose` and inspect stdout/stderr. | No token, no `token` header, no full headers. |
| C1.3 | Bad permissions | Make the token file `0644` on POSIX. | Exit `2` with a `chmod 600` message; no phone access. |
| C1.4 | Explicit missing file | Set `RUNALYZE_TOKEN_FILE` to a missing file. | Exit `2`; no fallback. |

### C2. Preparation

| ID | Check | Steps | Expected |
|---|---|---|---|
| C2.1 | Normal run first | Run once normally with the real paths, so the phone has no new measurements and the real CSV/state are up to date. | The real CSV/state are stable before the test. |
| C2.2 | Temporary copies | Copy the up-to-date real CSV and state to a temporary directory. | The copies contain every real measurement, all already done in the copied state. |
| C2.3 | Test row | Append a valid row to the temporary CSV with a fixed past date (for example `2020-01-02T06:55:00+01:00`) and invented values. | The row is accepted by the CSV reader. |
| C2.4 | Send only the test row | Run `--send --csv <tmp.csv> --state <tmp.json>`. | All real rows are already done; only the test row is sent. |

### C3. Smoke

| ID | Check | Steps | Expected |
|---|---|---|---|
| C3.1 | HRV 201 | Send the test row. | HRV returns 201; state `sent`. |
| C3.2 | HR 201 | Send the test row. | HR returns 201; state `sent`. |
| C3.3 | UI HRV | Open Runalyze → Health → HRV. | Date, time, value, type `awake`, source API match the sent data. |
| C3.4 | UI HR | Open Runalyze → Health → Resting heart rate. | Date, time, value match; the hour is the local carrier, not the UTC instant. |
| C3.5 | One entry per metric | Count the new entries. | One HRV and one HR entry for the test row. |

### C4. Duplicates

| ID | Check | Steps | Expected |
|---|---|---|---|
| C4.1 | Remove only the test entry | Remove the test row's entry from the temporary state; do not clear the whole state. | The other rows remain done. |
| C4.2 | Re-send | Run the same `--send`. | 422 `Duplicate`; state `already_present`; exit `0`. |
| C4.3 | No overwrite | Check the UI. | Still exactly one entry per metric; the existing value is unchanged. |
| C4.4 | No retry | Inspect the log. | The duplicate is not retried. |

### C5. Heart rate same day, different hour

Run the regression check A3 in a separate cycle, immediately after cleaning up the smoke entries. The smoke cycle creates two entries (HRV and HR). The A3 cycle creates two more entries if the server behaves as observed on 2 December 2026 (same date, different hour → second entry); clean up both before leaving the check. Do not mix the two cycles.

### C6. Cleanup

| ID | Check | Steps | Expected |
|---|---|---|---|
| C6.1 | Delete entries | Use the trash icon or “Delete multiple” in the Runalyze UI. | The test entries are gone. |
| C6.2 | Verify | Reload the HRV and resting-heart-rate tables. | No test entries remain. |
| C6.3 | Remove temporary files | Delete the temporary CSV/state copies. | No personal data remains in the temporary directory. |

### C7. Not tested on the real server

Do not induce partial errors, retries, token expiry/revocation, or undocumented Runalyze behavior on the real account. These are covered by the offline HTTP tests.

---

## D. Results

Use this template per run:

```text
Date:
Tester:
Desktop OS / Python:
Platform-Tools version:
Phone model:
Android version:
Kubios version:
Phone timezone:
Sections run: A / B / C
A1 mood:
A2 timezone:
A3 heart-rate behavior:
B1 transport:
B2 screen/app:
B3 filter/history:
B4 reading:
B5 time:
B6 limits:
C1 token:
C2 preparation:
C3 smoke:
C4 duplicates:
C5 same-day check:
C6 cleanup:
Problems found:
Follow-up ticket(s):
```

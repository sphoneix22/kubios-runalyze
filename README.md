# kubios-runalyze

> **Unofficial tool.** This project is not affiliated with, endorsed by, or
> sponsored by Kubios Oy or Runalyze. Kubios and Runalyze are trademarks of
> their respective owners. It is not a medical device and does not provide
> medical advice. See [DISCLAIMER.md](DISCLAIMER.md).

Read Kubios HRV **Readiness** measurements from the Android app, archive them in
a local CSV, and optionally send resting RMSSD and heart rate to
[Runalyze](https://runalyze.com) Free through its API.

The tool is a one-shot command-line program. It drives the Kubios app through
ADB, reads the History list and measurement details from the accessibility
tree (no OCR), merges new data into a local CSV, and prints a preview. Sending
is opt-in with `--send`.

Manual device and Runalyze checks are in
[`docs/manual-tests.md`](docs/manual-tests.md). Development design notes are
kept outside the published tree.

For the guided acceptance run:

```bash
bash scripts/manual-acceptance.sh
```

It uses temporary CSV/state files, never records the device serial, the token or
health values, and asks for confirmation before invasive checks. Results are
written to a temporary Markdown file. Real-device and real-Runalyze checks still
remain manual by design.

The formal manual acceptance target is Linux. The wizard also runs on macOS
(Homebrew `android-platform-tools` and Python 3.11) as a convenience run; record
it separately from the Linux acceptance. It never runs on the phone itself.

## Requirements

- Linux desktop with Python 3.11 or newer.
- Android Platform-Tools (`adb`) available on `PATH`.
- An Android phone with:
  - Developer options and USB debugging or wireless debugging enabled;
  - the Kubios HRV app installed and already logged in;
  - a valid IANA timezone and correct clock (automatic date/time recommended);
  - the phone unlocked when the tool runs (the tool wakes the screen but never
    bypasses a keyguard).
- A Runalyze account and API token only if you use `--send`.

Windows and macOS are not part of the manual acceptance: only path resolution
is automated there. Run the acceptance checks on Linux.

## Installation

From a checkout of this repository:

```bash
# Isolated command installed in ~/.local/bin (recommended)
pipx install .

# Or a per-user install
python3 -m pip install --user .

# Or a virtual environment
python3 -m venv .venv
. .venv/bin/activate
pip install .
```

Both `kubios-runalyze` and `python -m kubios_runalyze` run the same command.
From an uninstalled checkout, set `PYTHONPATH=src` so `python -m` uses this
source instead of an older installed package.

Check the installation without touching a phone or a token:

```bash
kubios-runalyze --version
kubios-runalyze --where
kubios-runalyze --help
```

`--where` prints the package directory that will actually run. It must be
inside this checkout (or its virtualenv); otherwise an older copy is still
installed. See [Upgrading](#upgrading) for update commands.

For development:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
python -m pytest
```

The test suite is fully offline: it uses synthetic UI dumps, a fake phone and a
fake HTTP transport, and never needs ADB, network access or a real token.

## Upgrading

Cloning or pulling this repository does **not** update an installed copy of the
command. Use the same installer that created it, from the new checkout:

| Installed with | Upgrade command |
| --- | --- |
| pipx | `pipx install --force .` |
| `pip install --user` | `python3 -m pip install --user --force-reinstall .` |
| a virtual environment | `pip install --force-reinstall .` (with the venv active) |
| editable install (`pip install -e .`) | `git pull` is enough |
| no install (running from the checkout) | `PYTHONPATH=src python3 -m kubios_runalyze ...` |

`pipx install .` without `--force` may leave an existing installation in place,
and `pipx reinstall` can reuse the original source path. Prefer
`pipx install --force .` from the new checkout.

After upgrading, verify the copy that will run:

```bash
hash -r  # if your shell caches command paths
kubios-runalyze --version
kubios-runalyze --where
```

The version must match this checkout and `--where` must point at it. If the
installed command still runs old code, bypass it with
`PYTHONPATH=src python3 -m kubios_runalyze ...` until the reinstall is done.

## Phone prerequisites and wireless pairing

The tool uses the standard Android Debug Bridge. It never runs `adb` through a
shell and never installs anything on the phone.

1. On the phone, enable **Developer options** and **USB debugging**.
2. Keep the phone and the computer on the same network for wireless debugging.
3. On the phone open **Developer options → Wireless debugging** and enable it.
4. Pair once from the computer using the pairing code shown by the phone:

   ```bash
   adb pair <phone-ip>:<pairing-port> <pairing-code>
   ```

5. Connect to the debugging port, or let the tool discover the phone through
   mDNS:

   ```bash
   adb connect <phone-ip>:<debug-port>
   adb devices -l
   ```

6. Run `kubios-runalyze`. With exactly one ready device no serial is needed.
   With more than one device the tool stops with exit code `3` and asks for an
   explicit choice. `--serial` wins over `ANDROID_SERIAL`.

A previously used wireless device is remembered as `last_device` in the state
file after a `--send` run and is tried again before mDNS discovery. USB is used
transparently when it is the only ready device. Pairing normally survives a
reboot; pair again if the phone forgot the computer or wireless debugging was
reset. If the device is `unauthorized` or `offline`, unlock it, confirm the
debugging authorization and reconnect.

The tool starts Kubios from a clean state, waits for the app window, and stops
with exit code `3` if the app is missing, shows a login/onboarding screen, is
covered by another package, or the UI no longer matches the supported layout.

## Default paths

Paths follow the XDG base directory specification on POSIX. Missing
directories are created with mode `0700`; new CSV and state files are created
with mode `0600`. The token directory is never created automatically.

| Data | Default on POSIX | Default on Windows | Override |
|---|---|---|---|
| CSV archive | `$XDG_DATA_HOME/hrv/kubios-readiness.csv` (`~/.local/share/hrv/kubios-readiness.csv`) | `%LOCALAPPDATA%\hrv\kubios-readiness.csv` | `--csv PATH`, `KUBIOS_CSV` |
| State | `$XDG_STATE_HOME/hrv/state.json` (`~/.local/state/hrv/state.json`) | `%LOCALAPPDATA%\hrv\state.json` | `--state PATH`, `KUBIOS_STATE` |
| Runalyze token | `$XDG_CONFIG_HOME/hrv/runalyze-token` (`~/.config/hrv/runalyze-token`) | `%APPDATA%\hrv\runalyze-token` | `RUNALYZE_TOKEN`, `RUNALYZE_TOKEN_FILE` |

Precedence is command-line flag, then environment variable, then default.
Relative paths are resolved from the current directory. A path that is a
directory or cannot be written is a storage error (exit code `4`).

The CSV and state files are readable only by their owner. If an existing file
is group- or world-readable, the tool prints a `chmod 600` warning but does not
change its permissions.

## Run examples

The default run reads the phone, updates the CSV and prints a preview. It never
reads the Runalyze token and never sends anything.

```bash
kubios-runalyze
```

Read every repeated measurement, not only the daily ones (the History filter is
turned off for the full pass and restored afterwards):

```bash
kubios-runalyze --all-measurements
```

Work with a specific CSV and state file:

```bash
kubios-runalyze --csv ~/hrv/kubios.csv --state ~/hrv/state.json
```

Read only measurements on or after a local date. `--since` limits acquisition
only; it does not prevent already archived rows from being sent.

```bash
kubios-runalyze --since 2026-12-01
```

Choose a device when more than one is connected:

```bash
kubios-runalyze --serial 192.0.2.10:5555
```

Save the raw UI dumps for diagnosis. The directory is created `0700`, the
warning is printed, and the dumps may contain personal health data:

```bash
kubios-runalyze --debug-dir ~/kubios-debug --verbose
```

Dumps are named sequentially, `0001.xml`, `0002.xml`, and so on. Without
`--debug-dir` no dump is written. With `--verbose` the log includes raw History
labels, scan details and, for `--send`, the request payloads. The token is
always redacted.

Send pending measurements:

```bash
kubios-runalyze --send
```

`--send` still prints the preview and the counts. It validates the token before
touching the phone, sends in chronological order and stores the outcome of every
endpoint immediately.

## What `--send` does

- **HRV (RMSSD)** is sent once per distinct UTC instant with
  `measurement_type: awake` and `source: api`. A `422 Duplicate` means
  Runalyze already has that instant: it is reported as `already_present` and is
  not retried.
- **Resting heart rate** is sent at most once per local calendar date. The tool
  chooses the daily measurement when available, otherwise the earliest local
  measurement of that date; the other measurements of the date are marked
  `skipped: same_day_heart_rate` once the chosen one reaches a final state.
  The `date_time` carrier uses the local wall-clock time with `Z`, as the
  Runalyze contract requires.
- **Existing values are never overwritten.** A duplicate is not an error
  (exit `0`) when Runalyze confirms it. To replace a value, delete the entry in
  the Runalyze web UI and send again.
- `rejected` (validation) is terminal for that endpoint and does not stop the
  other endpoint. `blocked` (authentication, forbidden, not found, redirect) and
  `failed` (network, timeout, rate limit, server error after retries) abort the
  send; the remaining work is retried on the next run.
- Transient failures are retried up to three attempts with short backoff.
  Redirects are never followed. HTTP 408, 429 and 5xx are retryable; 400, 401,
  403, 404, 409 and 422 are not.
- The state file records the outcome per endpoint (`hrv` and `hr`
  independently), so a partial success or a crash never loses the confirmed
  side and the next run retries only what is missing.

## Runalyze token

The token is read in this order:

1. `RUNALYZE_TOKEN` (stripped; an empty value is an error);
2. `RUNALYZE_TOKEN_FILE` (an explicitly named file that is missing is an
   error, with no fallback to the default);
3. the default token file shown above.

On POSIX the file must be private (`0600`). A file readable by group or others
is rejected with exit code `2` and a `chmod 600` message; the tool never fixes
permissions silently. The directory is not created for you.

```bash
install -m 700 -d ~/.config/hrv
install -m 600 /dev/null ~/.config/hrv/runalyze-token
# put the token on a single line, for example with your secret store
```

There is no `--token` flag: keep the token out of argv and shell history. The
token, its URL-encoded variants and full request headers are never written to
the output. Only `--send` uses the network, and only to
`https://runalyze.com`.

## Runalyze is not readable and is not overwritten

The Runalyze Free API used here is write-only: the tool cannot read what
Runalyze already contains. The preview therefore reflects only the local CSV
and state file. It cannot know whether a value is already present on the
server.

Runalyze protects HRV by rejecting a duplicate UTC instant, and protects heart
rate only when both the local date and the time match. The local state file is
the only guard that prevents the tool from trying a second heart-rate entry for
the same day. Existing values are never overwritten automatically.

## Heart-rate state-loss risk

If the state file is deleted, lost, corrupted or restored from an old backup,
the CSV rows become pending again. HRV is still protected: a repeated instant
gets `422 Duplicate`. Resting heart rate is not fully protected: if the daily
measurement has changed and is sent with a different time on the same local
date, Runalyze can create a **second entry** for that date.

Before relying on this tool, and before any operation that may lose state:

- **Back up the state file** together with the CSV. Both are local health data;
  keep the backup private.
- **Check the Runalyze UI** after a state loss and before sending.
- If a second resting-heart-rate entry appears, **delete one manually** in the
  Runalyze web UI (Health → Resting heart rate). The tool has no delete
  operation and cannot clean it up for you.

This is an accepted, documented limitation (option A in the specification), not
a bug: Runalyze does not deduplicate heart rate by date alone.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success: CSV updated, preview printed, all sends `sent`/`already_present`, expected skips, non-blocking warnings, or zero measurements. |
| `1` | Unexpected internal error (bug or unhandled exception). |
| `2` | Usage or configuration: invalid flag, malformed or future `--since`, missing/insecure token with `--send`, explicit missing token file. |
| `3` | Phone, ADB or Kubios UI: no device, pairing, `unauthorized`/`offline`, multiple devices without `--serial`, keyguard, app not launchable, changed UI, unusable filter, scan limit, changed date/timezone. |
| `4` | Local storage: corrupt CSV/state, unreadable or unwritable path, busy lock, state write failure after a successful POST. |
| `5` | Completed with problems: discarded measurement, invalid CSV row, rejected/failed/blocked endpoint, retryable state without a CSV row, missing selected HR. |

A fatal error wins over `5`. Expected conditions such as duplicate HRV, expected
same-day HR skips, unread optional fields, an ambiguous DST hour resolved with
`fold=0`, a failed filter restore, an unknown Kubios version that still reads,
or a desktop clock skew warning do not change a successful `0`.

## Privacy and data handling

- The CSV archive and the state file contain personal health data. They are
  created `0600` and should be protected like any medical record.
- `--debug-dir` writes raw accessibility dumps that may contain health values
  and screens. The directory is `0700`; delete it when the diagnosis is done.
  No dump is written unless the flag is present.
- The token is never printed and request headers are never logged. With
  `--verbose`, RMSSD/heart-rate payloads may appear, but the token is redacted.
- The tool has no telemetry and no background service. Without `--send` it only
  talks to the phone through ADB. With `--send` it only POSTs to
  `https://runalyze.com`.
- No token, real dump, personal CSV or health value belongs in the repository.
- Values come from the app's text nodes, never from OCR or image
  classification.

## License

MIT. See [LICENSE](LICENSE). The license covers this project's code only; it
does not grant any rights to Kubios or Runalyze software, data or trademarks.
See [DISCLAIMER.md](DISCLAIMER.md) for the non-affiliation and terms-of-service
notes.

## Known limits

- The Runalyze Free API is write-only: no read, update or delete. Cleanup and
  duplicate resolution are manual in the web UI.
- One resting-heart-rate entry per local date is enforced only by the local
  state. Read the state-loss risk above.
- Only the Kubios UI versions and layouts covered by the synthetic fixtures
  (currently `1.8.14`, English/mixed labels) are supported. A changed UI fails
  explicitly with exit code `3`; there is no OCR or guesswork.
- The History scan is bounded to 300 swipes and 15 minutes. With a short real
  history this bound is verified only by fixtures and a reduced viewport, not
  on a long real history.
- Manual acceptance is on Linux. Windows and macOS path resolution is unit
  tested, but running the tool there is not part of the acceptance.
- The token must already be valid. Expiry/revocation is reported as `401/403`
  (`blocked`, exit `5`); the tool cannot renew it.
- The tool is a one-shot command. Use cron or a systemd timer if you want
  periodic runs; they are not built in.

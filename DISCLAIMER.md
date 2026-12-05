# Disclaimer and trademarks

This project is an independent, unofficial tool. It is **not affiliated with,
endorsed by, sponsored by, or approved by Kubios Oy or Runalyze**. "Kubios",
"Kubios HRV", and "Runalyze" are trademarks of their respective owners. No
Kubios or Runalyze logo, source code, or proprietary asset is included in this
repository.

## What the tool does

The tool drives the Kubios HRV Android app on a device you control through
Android's ADB and `uiautomator` interfaces. It reads the values that the app
already displays to you, then optionally sends your own measurements to
Runalyze's documented Personal API using your own token. It does not bypass
authentication, extract the app's private database, use undocumented APIs, or
redistribute Kubios or Runalyze content.

Automating the Kubios UI is not explicitly mentioned in the Kubios general
Terms of Use. It is also not explicitly authorized there. Kubios may change the
app, its UI, or its terms at any time, and service-specific terms or an EULA may
also apply. Use the tool only on your own account and device, and check the
current terms before relying on it.

## Terms of service

- Kubios Terms of Use (effective 6 June 2023):
  <https://kubios.com/terms-of-use>.
  The general terms grant a personal, non-transferable, revocable license to
  use the service and allow exporting your own data to third-party services.
  They do not explicitly authorize or prohibit UI automation.
- Runalyze Terms of Service (version 1.1, 22 March 2018):
  <https://runalyze.com/en/legal/tos>.
- Runalyze Personal API:
  <https://runalyze.com/help/article/personal-api>.
  Runalyze documents personal API tokens for importing your own data and asks
  users to respect fair use.

This is a technical summary, not legal advice. You are responsible for
complying with the terms that apply to you and for the data you export.

## Health disclaimer

This software is not a medical device and does not provide medical advice. It
only exports values displayed by the Kubios HRV app. Health measurements and
the resulting CSV or Runalyze entries are personal data; protect them
accordingly. Use the software at your own risk and under the MIT license's
"as is" terms.

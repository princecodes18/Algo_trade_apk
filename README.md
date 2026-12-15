# Algo_trade_apk

An Android app that runs a small Flask trading dashboard for the [Dhan](https://dhanhq.co/docs/v2/) API
on the phone itself, using [Chaquopy](https://chaquo.com/chaquopy/) (Python inside the APK) and a WebView.
Pages: dashboard (account, positions, P&L), markets, ICT chart, research and a trading journal.

**Monitor only.** The app never places or cancels orders, exits positions or turns on Dhan's kill switch,
even when a daily trading rule trips (covered by `tests/test_phone.py`).
The buttons are hidden and the server refuses those requests (`MONITOR_ONLY`, `app/__init__.py`).
Dhan accepts order calls only from a whitelisted static IP, which a mobile connection does not have.
This is not investment advice, and nothing here claims any strategy is profitable.

## Credentials

Nothing secret is in this repo or the APK. You type your Dhan client ID, PIN and 6-digit TOTP code on the
login page; only Dhan's 24-hour access token is kept, in the app's private storage (no Android backup).
Use a screen lock: whoever opens the app sees your account. Never commit `.env`, tokens or keystores.

## Build

Needs Windows, a JDK 17+ on `PATH`, and these folders in `%USERPROFILE%\android-dev` (or set `ANDROID_DEV`):

| Folder | What |
|---|---|
| `sdk` | Android command-line tools, `platforms/android-36`, `build-tools/36.0.0` (`platform-tools` and `emulator` only to test) |
| `gradle-9.9.4` | [Gradle](https://gradle.org/releases/) |
| `python312pkg` | Python 3.12 (the NuGet `python` package, unpacked); must match the app's Python version |

```powershell
.\android\build.ps1             # APK for a phone (arm64) -> android\algo-trading.apk
.\android\build.ps1 -Emulator   # also x86_64, for the Android emulator
```

The APK is signed with your own `%USERPROFILE%\.android\debug.keystore`. Keep that file: an APK signed with
another key cannot update the installed app (uninstalling deletes the phone's journal).
The APK holds `app/`, the two `ict-smc-algo` scripts it imports and `android/requirements.txt`.
numpy and pandas are the newest versions Chaquopy has for Android (1.26.2 and 2.1.3).

## Install

1. Copy `android\algo-trading.apk` to the phone (USB cable).
2. Open it in the Files app and allow "Install unknown apps" when asked.
3. Open **Algo Trading** and sign in.

Needs a 64-bit phone on Android 7 or newer. Android can stop the app in the background, so it is only
dependable while open. The journal, plans and chart drawings live on the phone only.

## Tests

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.\.venv\Scripts\pytest
```

Dhan calls are mocked. For the phone's exact library versions, install `android/requirements.txt` instead.

## Not tested on a real phone

Run only in the Android emulator: login with a real account, mobile data, the live price feed and
Android closing the app in the background were not tested.

## Licence

No licence file yet, so all rights are reserved by default. Third-party code is credited in
`docs/THIRD_PARTY_NOTICES.md`.

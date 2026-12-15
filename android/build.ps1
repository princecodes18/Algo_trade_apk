# Builds the APK. Tools are expected in %USERPROFILE%\android-dev (see README.md here).
#   .\android\build.ps1             APK for a phone (arm64)
#   .\android\build.ps1 -Emulator   also runs on the PC's emulator (adds x86_64)
param([switch]$Emulator)
$ErrorActionPreference = "Stop"
$dev = if ($env:ANDROID_DEV) { $env:ANDROID_DEV } else { "$env:USERPROFILE\android-dev" }
$env:ANDROID_HOME = "$dev\sdk"
$env:GRADLE_USER_HOME = "$dev\gradle-home"
$env:ANDROID_BUILD_DIR = "$dev\build"
$env:CHAQUOPY_PYTHON = "$dev\python312pkg\tools\python.exe"
$abis = if ($Emulator) { "arm64-v8a,x86_64" } else { "arm64-v8a" }
& "$dev\gradle-9.9.4\bin\gradle.bat" -p $PSScriptRoot --no-daemon --project-cache-dir "$dev\gradle-project" assembleRelease "-Pabis=$abis"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$apk = "$dev\build\app\outputs\apk\release\app-release.apk"
Copy-Item $apk "$PSScriptRoot\algo-trading.apk" -Force
Write-Output "APK: $PSScriptRoot\algo-trading.apk"

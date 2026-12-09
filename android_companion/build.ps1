$ErrorActionPreference = "Stop"
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Sdk = "C:\Users\madha\AppData\Local\Android\Sdk"
$BuildTools = "$Sdk\build-tools\35.0.0"
$AndroidJar = "$Sdk\platforms\android-35\android.jar"
$JbrBin = "C:\Program Files\Android\Android Studio\jbr\bin"

$Out = "$Root\build"
$Gen = "$Out\gen"
$Obj = "$Out\obj"
$Dex = "$Out\dex"
New-Item -ItemType Directory -Force -Path $Out, $Gen, $Obj, $Dex | Out-Null

# 1. Compile resources with aapt2
& "$BuildTools\aapt2.exe" compile --dir "$Root\res" -o "$Out\res.zip"
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed" }

$ResZips = @("$Out\res.zip")
if (Test-Path "$Out\raw_res") {
    & "$BuildTools\aapt2.exe" compile --dir "$Out\raw_res" -o "$Out\raw_res.zip"
    if ($LASTEXITCODE -ne 0) { throw "aapt2 compile raw_res failed" }
    $ResZips += "$Out\raw_res.zip"
}

& "$BuildTools\aapt2.exe" link `
    -I $AndroidJar `
    --manifest "$Root\AndroidManifest.xml" `
    -0 .mp4 `
    -o "$Out\unsigned-unaligned.apk" `
    --java $Gen `
    $ResZips
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed" }

# 2. Compile Java sources (explicitly target 17 for d8 compatibility)
$JavaFiles = Get-ChildItem -Recurse -Filter *.java -Path "$Root\src", $Gen | ForEach-Object { $_.FullName }
& "$JbrBin\javac.exe" --release 17 -cp $AndroidJar -d $Obj $JavaFiles
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

# 3. Convert class files to DEX
$ClassFiles = Get-ChildItem -Recurse -Filter *.class -Path $Obj | ForEach-Object { $_.FullName }
& "$BuildTools\d8.bat" --lib $AndroidJar --output $Dex $ClassFiles
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

# 4. Add classes.dex to APK (using jar from JBR)
Push-Location $Dex
& "$JbrBin\jar.exe" uf "$Out\unsigned-unaligned.apk" classes.dex
Pop-Location
if ($LASTEXITCODE -ne 0) { throw "jar uf failed" }

# 5. Zipalign
& "$BuildTools\zipalign.exe" -f 4 "$Out\unsigned-unaligned.apk" "$Out\unsigned.apk"
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }

# 6. Sign with debug keystore (create if missing)
$Keystore = "$env:USERPROFILE\.android\debug.keystore"
if (-not (Test-Path $Keystore)) {
    & "$JbrBin\keytool.exe" -genkeypair -v -keystore $Keystore -storepass android -alias androiddebugkey -keypass android -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Android Debug,O=Android,C=US"
}

$SignedApk = "$Out\uada-companion.apk"
& "$BuildTools\apksigner.bat" sign --ks $Keystore --ks-pass pass:android --key-pass pass:android --ks-key-alias androiddebugkey --out $SignedApk "$Out\unsigned.apk"
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }

Write-Output "Built signed APK: $SignedApk"

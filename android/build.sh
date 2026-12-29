#!/bin/sh
# Builds the Android app without Android Studio. Needs javac, aapt, dalvik-exchange, zipalign, apksigner and an android.jar.
set -e
# The signing key and its password are yours alone; neither belongs in the repository. An update must be signed with the same key.
export KEY_PASS="${KEY_PASS:?Set KEY_PASS to the password of signing.jks (a new key is made with it if there is none)}"
cd "$(dirname "$0")"
JAR=${ANDROID_JAR:?Set ANDROID_JAR to an android.jar (API 34)}
OUT=$(mktemp -d)
aapt package -f -M AndroidManifest.xml -S res -I "$JAR" -F "$OUT/a.apk" -J "$OUT"
mkdir "$OUT/classes"
javac -nowarn -Xlint:-options --release 8 -cp "$JAR" -d "$OUT/classes" "$OUT"/R.java src/app/reelresearcher/*.java
dalvik-exchange --dex --min-sdk-version=26 --output="$OUT/classes.dex" "$OUT/classes"
(cd "$OUT" && aapt add a.apk classes.dex >/dev/null)
zipalign -f 4 "$OUT/a.apk" "$OUT/b.apk"
[ -f signing.jks ] || keytool -genkeypair -keystore signing.jks -storepass "$KEY_PASS" -alias app -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Reel Researcher"
apksigner sign --ks signing.jks --ks-pass env:KEY_PASS --out "${1:-reel-researcher.apk}" "$OUT/b.apk"
rm -r "$OUT"

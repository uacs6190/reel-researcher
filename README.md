# Reel Researcher

Share an Instagram reel, an Instagram post with pictures or a YouTube video from your Android phone. Your Windows PC works
out what is in it, checks the projects and ideas it finds with Claude, and files a short summary in a local, searchable
library.

- `app/` is the program for the PC. Start with [its README](app/README.md): it explains how to install and use it.
- `android/` is the source of the small phone app. A built copy is in `app/reel-researcher.apk`.
- [app/NOTICE.md](app/NOTICE.md) names borrowed ideas and code.

Your settings, pairing code and library stay on your PC. `.gitignore` keeps them out of this repository.

## Tests

```
cd app
python -m pip install -r requirements.txt pytest
python -m pytest tests
```

The tests use a stand-in for Claude, so they cost nothing.

## Building the phone app

`ANDROID_JAR=/path/to/android.jar KEY_PASS=your-password android/build.sh`

It signs with `android/signing.jks` and makes that key if there is none. An app signed with a new key does not install over the
supplied one: remove the old app from the phone first.

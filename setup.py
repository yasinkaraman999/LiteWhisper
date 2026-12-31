from setuptools import setup

APP = ["main.py"]
ICON_FILE = "logos/AppIcon.icns"

DATA_FILES = [
    (
        "logos",
        [
            "logos/lite-whisper-no-bg-colored.png",
            "logos/lite-whisper-no-bg-white.png",
            "logos/lite-whisper-transparent-colored-logo.png",
            "logos/lite-whisper-white-bg-logo.png",
        ],
    ),
]
OPTIONS = {
    "argv_emulation": False,
    "iconfile": ICON_FILE,
    "plist": {
        "CFBundleName": "LiteWhisper",
        "CFBundleDisplayName": "LiteWhisper",
        "CFBundleIdentifier": "com.yasinkaraman.litewhisper",
        "CFBundleShortVersionString": "0.10.0",
        "CFBundleVersion": "0.10.0",
        "LSUIElement": True,
        # Prevent macOS App Nap from throttling the menu-bar process while
        # no window is visible; App Nap delays CGEventTap callbacks and causes
        # macOS to disable the global hotkey tap by timeout.
        "NSAppSleepDisabled": True,
        "NSMicrophoneUsageDescription": "LiteWhisper needs microphone access to turn what you say into text.",
        "NSAppleEventsUsageDescription": "LiteWhisper needs to control other apps so it can paste the transcribed text.",
    },
    "packages": [
        "rumps",
        "pynput",
        "sounddevice",
        "numpy",
        "requests",
        # Unpack certifi on disk instead of zipping it into python314.zip:
        # otherwise certifi.where() extracts cacert.pem into /var/folders/.../T/
        # and caches that path forever; once macOS cleans temp files after a
        # few days, every HTTPS request fails with "invalid path".
        "certifi",
        "_sounddevice_data",
        "AVFoundation",
        "faster_whisper",
        "ctranslate2",
        "tokenizers",
        "huggingface_hub",
        "av",
        "onnxruntime",
        "tqdm",
        "noisereduce",
        "scipy",
        "webrtcvad",
    ],
    # PIL is pulled in transitively (unused by us) and ships a liblzma.dylib
    # that fails codesign's strict validation — excluding it avoids that
    # entirely and trims the bundle since we never import PIL at runtime.
    # matplotlib is noisereduce's optional plotting dependency, never
    # imported by our code path — excluding it keeps the bundle smaller.
    "excludes": ["PIL", "matplotlib"],
}

setup(
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)

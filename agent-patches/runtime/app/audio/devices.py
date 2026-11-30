from .recorder import AudioRecordingError, input_devices


def main() -> int:
    try:
        default, devices = input_devices()
    except Exception as exc:
        print(f"Unable to query audio devices: {exc}")
        return 1

    print("Default input device:")
    print(default["name"] if default else "None")
    print("\nAvailable input devices:")
    if not devices:
        print("None")
        return 1
    for device in devices:
        marker = "*" if default and device["index"] == default["index"] else " "
        rate = int(round(device["default_samplerate"]))
        print(f"{marker} [{device['index']}] {device['name']} ({rate} Hz)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


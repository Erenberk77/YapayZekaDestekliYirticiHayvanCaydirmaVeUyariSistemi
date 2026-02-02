import os

os.environ["LIBCAMERA_RPI_TUNING_FILE"] = "/usr/share/libcamera/ipa/rpi/pisp/imx708.json"

from app.detector_service import DetectorService


def main():
    d = DetectorService()
    try:
        d.start()
        d.run()
    except KeyboardInterrupt:
        print("Durduruldu (Ctrl+C)")
    finally:
        d.stop()


if __name__ == "__main__":
    main()

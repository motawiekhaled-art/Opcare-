"""Independent ONVIF client check of the simulated camera (tools/simulators/onvif_camera.py), built on onvif-zeep-async
(MIT, the ONVIF client Home Assistant uses; zeep validates the answers against the ONVIF WSDLs). Test-only, never
part of the product. Run with a Python that has onvif-zeep-async:

    python tools/interop/onvif_zeep_check.py HOST PORT USER PASSWORD

Prints one JSON object with what the client read; exits 1 on any error.
"""
import asyncio
import datetime as dt
import json
import sys

from onvif import ONVIFCamera


async def main(host: str, port: int, user: str, password: str) -> dict:
    cam = ONVIFCamera(host, port, user, password)
    await cam.update_xaddrs()
    dev = await cam.create_devicemgmt_service()
    info = await dev.GetDeviceInformation()
    media = await cam.create_media_service()
    profiles = await media.GetProfiles()
    uri = await media.GetStreamUri({"StreamSetup": {"Stream": "RTP-Unicast", "Transport": {"Protocol": "RTSP"}},
                                    "ProfileToken": profiles[0].token})
    events = await cam.create_events_service()
    props = await events.GetEventProperties()
    manager = await cam.create_pullpoint_manager(dt.timedelta(seconds=60), lambda: None)
    msgs = await manager.get_service().PullMessages({"Timeout": dt.timedelta(seconds=1), "MessageLimit": 10})
    topics = sorted(m.Topic._value_1 for m in msgs.NotificationMessage)
    await manager.shutdown()
    await cam.close()
    return {"manufacturer": info.Manufacturer, "model": info.Model, "firmware": info.FirmwareVersion,
            "profiles": [(p.token, p.VideoEncoderConfiguration.Encoding, p.VideoEncoderConfiguration.Resolution.Width,
                          p.VideoEncoderConfiguration.Resolution.Height) for p in profiles],
            "stream_uri": uri.Uri, "topic_set": bool(props.TopicSet), "initial_messages": topics}


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(main(sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]))))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)

"""Refresh ``backend/app/data/hms_actions.json`` — the buttons of an HMS fault, per model.

The source is Bambu's own endpoint, as Bambu Studio's: ``HMSQuery`` reads its shipped
``hms_action_<prefix>.json`` and then downloads ``GetActionImage.php?v=<version>&d=<prefix>`` at most
daily, the download replacing the file (BS62 ``HMS.cpp``). So:

* with no argument the whole endpoint is fetched and the file rewritten (how it was built);
* ``--device PREFIX`` (repeatable) fetches that prefix with ``d=`` and merges ONLY its own rows
  into its bucket, the other buckets kept;
* ``--bs-file PREFIX=PATH`` is the fallback when the endpoint does not answer for a prefix: Bambu
  Studio's shipped file, again only rows whose ``device`` is the prefix — a shipped file also
  carries ``device: "default"`` rows, and poured into a prefix bucket they would answer from the
  prefix and never reach ``default`` (N01 stage D §6, review D1-03).

An action id Bambu Studio's ``ActionButton`` does not know is skipped with a warning: Studio
creates no button for it either. Record each prefix's source in ``backend/app/data/hms/README.md``.
"""

import argparse
import asyncio
import json
from pathlib import Path

import httpx

HMS_ACTIONS_JSON_PATH = "backend/app/data/hms_actions.json"
HMS_REQUEST_URL = "https://e.bambulab.com/hms/GetActionImage.php"

HMS_ID_TO_ACTION_NAME_MAP: dict[int, str] = {
    2: "RESUME_PRINTING",
    3: "RESUME_PRINTING_DEFECTS",
    4: "RESUME_PRINTING_PROBELM_SOLVED",
    5: "STOP_PRINTING",
    6: "CHECK_ASSISTANT",
    7: "FILAMENT_EXTRUDED",
    8: "RETRY_FILAMENT_EXTRUDED",
    9: "CONTINUE",
    10: "LOAD_VIRTUAL_TRAY",
    11: "OK_BUTTON",
    12: "FILAMENT_LOAD_RESUME",
    13: "JUMP_TO_LIVEVIEW",
    23: "NO_REMINDER_NEXT_TIME",
    24: "REFRESH_NOZZLE",
    25: "IGNORE_NO_REMINDER_NEXT_TIME",
    27: "IGNORE_RESUME",
    28: "PROBLEM_SOLVED_RESUME",
    29: "TURN_OFF_FIRE_ALARM",
    34: "RETRY_PROBLEM_SOLVED",
    35: "STOP_DRYING",
    37: "CANCLE",  # Note: "CANCLE" is intentionally misspelled in the BambuStudio source code
    39: "REMOVE_CLOSE_BTN",
    41: "PROCEED",
    49: "OK_JUMP_RACK",
    51: "ABORT",
    54: "DISABLE_PURIFICATION",
    57: "DONT_REMIND_NEXT_TIME",
    10000: "DBL_CHECK_CANCEL",
    10001: "DBL_CHECK_DONE",
    10002: "DBL_CHECK_RETRY",
    10003: "DBL_CHECK_RESUME",
    10004: "DBL_CHECK_OK",
    75: "AMS_RESUME_REMIND",  # BS62: "Ignore. Don't Remind Next Time"
}


def _mapped(item: dict) -> list[str]:
    mapped_actions = []
    for hms_id in item["actions"]:
        if hms_id not in HMS_ID_TO_ACTION_NAME_MAP:
            print(f"Warning: Unrecognized HMS action ID {hms_id} for error code {item['ecode']}")
        else:
            mapped_actions.append(HMS_ID_TO_ACTION_NAME_MAP[hms_id])
    return mapped_actions


def _own_rows(rows: list[dict], device: str) -> dict[str, list[str]]:
    """The rows of ``device`` itself, as ``{ecode: [action names]}``; another device's rows never."""
    return {item["ecode"]: _mapped(item) for item in rows if item.get("device") == device}


def merge_devices(devices: list[str], bs_files: dict[str, str]) -> dict[str, str]:
    """Fetch each prefix with ``d=``, fall back to its shipped file; returns ``{prefix: source}``."""
    path = Path(HMS_ACTIONS_JSON_PATH)
    current = json.loads(path.read_text(encoding="utf-8"))
    sources: dict[str, str] = {}
    for device in devices:
        rows, source = None, None
        try:
            response = httpx.get(HMS_REQUEST_URL, params={"d": device}, timeout=60, follow_redirects=True)
            if response.status_code == 200:
                body = response.json()
                rows, source = body.get("data") or [], f"endpoint d={device} ver {body.get('ver')}"
        except (httpx.HTTPError, ValueError) as exc:
            print(f"{device}: endpoint failed ({exc})")
        if not rows and device in bs_files:
            body = json.loads(Path(bs_files[device]).read_text(encoding="utf-8"))
            rows, source = body.get("data") or [], f"Bambu Studio file {bs_files[device]} ver {body.get('ver')}"
        if not rows:
            print(f"{device}: no source answered — left as it was")
            continue
        current[device] = _own_rows(rows, device)
        sources[device] = source
        print(f"{device}: {len(current[device])} codes from {source}")
    path.write_text(json.dumps(current, indent=4) + "\n", encoding="utf-8")
    return sources


async def main():
    error_to_action_map: dict[str, list[str]] = {}
    # get the json response from the url
    response = httpx.get(HMS_REQUEST_URL, timeout=60, follow_redirects=True)
    if response.status_code == 200:
        data = response.json()
        ready_data = {}
        for item in data["data"]:
            # error_code = item["ecode"][:4] + "_" + item["ecode"][4:]
            mapped_actions = []
            for hms_id in item["actions"]:
                if hms_id not in HMS_ID_TO_ACTION_NAME_MAP:
                    print(f"Warning: Unrecognized HMS action ID {hms_id} for error code {item['ecode']}")
                else:
                    mapped_actions.append(HMS_ID_TO_ACTION_NAME_MAP.get(hms_id, f"UNKNOWN_ACTION_{hms_id}"))
            print(f"ecode: {item['ecode']}, actions: {mapped_actions}, device: {item['device']}")
            if item["device"] not in ready_data:
                ready_data[item["device"]] = {}
            ready_data[item["device"]][item["ecode"]] = mapped_actions
            # ready_data.append(
            #     {
            #         "ecode": item["ecode"],
            #         "actions": mapped_actions,
            #         "device": item["device"],
            #     }
            # )
        with open(HMS_ACTIONS_JSON_PATH, "w") as f:
            json.dump(ready_data, f, indent=4)
    else:
        print("Failed to fetch data")
    print(error_to_action_map)

    # autogenerate


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--device", action="append", default=[], help="a serial prefix to fetch with d=")
    parser.add_argument("--bs-file", action="append", default=[], help="PREFIX=PATH of a shipped hms_action file")
    args = parser.parse_args()
    if args.device:
        files = dict(entry.split("=", 1) for entry in args.bs_file)
        for prefix, source in merge_devices(args.device, files).items():
            print(f"source {prefix}: {source}")
    else:
        asyncio.run(main())

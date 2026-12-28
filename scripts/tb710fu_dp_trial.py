"""Run one TB710FU DisplayPort trial over an already paired SSH connection."""

import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from uuid import UUID


LEVELS = ("auto", "survey", "identify", "route", "dpcd", "edid",
          "train", "pattern", "mirror", "release")
PATHS = ("inherited", "geni", "gpio")
POLICIES = ("normal", "wait", "early", "spaced")
RATES = (0, 1620, 2700, 5400)
TIMINGS = ("edid", "480p", "720p", "1080p")
CHUNKS = (16, 8, 4)
ON_CONNECT = 10_000_000
BASE = "kern.tb710fu_dp_"
SYSCTL = "/usr/sbin/sysctl"
SEQUENCED = ("wcd_status", "aux_diag", "bus", *(f"trace{i}" for i in range(8)))
FIELDS = ("trial", "evidence", "status", *SEQUENCED, "evidence", "trial")
SCREENS = (
    'ObjC.import("AppKit");ObjC.import("CoreGraphics");'
    'var r={appkit:Number($.NSScreen.screens.count)};'
    'try{var n=Ref(),a=Ref();'
    'if($.CGGetOnlineDisplayList(0,null,n)==0)r.online=Number(n[0]);'
    'if($.CGGetActiveDisplayList(0,null,a)==0)r.active=Number(a[0]);'
    '}catch(e){} JSON.stringify(r)'
)
# Strip the display name on the tablet. Trace pages contain wire metadata only.
READ = f"""set -e
{SYSCTL} -n kern.uuid
for key in {' '.join(FIELDS)}; do
    value=$({SYSCTL} -n "{BASE}$key")
    printf '%s\\n' "$value" | /usr/bin/sed -E 's/name=.* mode=/mode=/'
done
/usr/bin/osascript -l JavaScript -e '{SCREENS}' 2>/dev/null || echo '{{}}'
"""


class TrialError(Exception):
    pass


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("status", *LEVELS))
    p.add_argument("--path", choices=PATHS, help="default: geni for manual trials")
    p.add_argument("--policy", choices=POLICIES, default="normal")
    p.add_argument("--phy-first", action="store_true")
    p.add_argument("--on-connect", action="store_true",
                   help="preselect one manual trial before the next valid DP connection")
    p.add_argument("--chunk", type=int, choices=CHUNKS, default=16)
    p.add_argument("--rate", type=int, choices=RATES, default=0)
    p.add_argument("--lanes", type=int, choices=(0, 1, 2, 4), default=0)
    p.add_argument("--timing", choices=TIMINGS, default="edid")
    p.add_argument("--host", default="tb710fu", help="paired OpenSSH host alias")
    p.add_argument("--prompt", action="store_true",
                   help="ask for administrator approval on the tablet instead of sudo -n")
    p.add_argument("--receipt", type=Path, help="pin kernel_uuid from built.json")
    p.add_argument("--out", type=Path, help="save a JSON record here instead of ~/.tb710fu/dp-trials")
    p.add_argument("--dry-run", action="store_true", help="encode only, without connecting")
    return p


def encode(args):
    level = None if args.action == "status" else LEVELS.index(args.action)
    if args.on_connect and level in (None, 0, 9):
        raise TrialError("Preselect a trial from survey through mirror.")
    marker = ON_CONNECT if args.on_connect else 0
    if level in (None, 0, 1, 9):
        if (args.path or args.phy_first or args.policy != "normal" or args.chunk != 16
                or args.rate or args.lanes or args.timing != "edid"):
            raise TrialError("This action takes no route or link options.")
        return None if level is None else marker + level * 10
    path = PATHS.index(args.path or "geni")
    policy = POLICIES.index(args.policy)
    if policy and path != 1:
        raise TrialError("Only GENI uses a bus policy.")
    if level < 4 and (not path or args.phy_first or args.chunk != 16):
        raise TrialError("Inherited routing, PHY order and AUX chunks start at dpcd.")
    if level < 6 and (args.rate or args.lanes or args.timing != "edid"):
        raise TrialError("Rate, lanes and timing start at train.")
    if args.phy_first:
        path = (5, 3, 4)[path]
    return (marker + path + 10 * level + 100 * policy + 1000 * RATES.index(args.rate)
            + 10000 * TIMINGS.index(args.timing) + 100000 * args.lanes
            + 1000000 * CHUNKS.index(args.chunk))


def fields(line):
    # Training data has comma-separated nested err= values. Only read top-level fields.
    return dict(re.findall(r"(?:^|[ (])(\w+)=([^ )]+)", line))


def decode(raw):
    lines = raw.strip().splitlines()
    if len(lines) != len(FIELDS) + 2 or "name=" in raw:
        raise TrialError("Unexpected or unredacted snapshot. No raw output saved.")
    uid = str(UUID(lines[0])).upper()
    data = dict(zip(FIELDS, lines[1:-1]))
    screens = json.loads(lines[-1])
    if not isinstance(screens, dict):
        raise TrialError("Invalid display count.")
    counts = {k: screens[k] for k in ("appkit", "online", "active") if type(screens.get(k)) is int}
    if data["trial"] != lines[1] or data["evidence"] != lines[2]:
        return None
    seq = fields(data["evidence"]).get("seq", "")
    if not seq.isdecimal() or not data["trial"].isdecimal():
        raise TrialError("Missing selector or receipt.")
    if any(fields(data[k]).get("seq") != seq for k in SEQUENCED):
        return None
    return dict(data, kernel_uuid=uid, screens=counts, at=datetime.now(timezone.utc).isoformat())


def ssh(host, command, *, write=False, prompt=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise TrialError("Use a paired OpenSSH host alias.")
    argv = ["ssh", "-T"]
    for opt in ("BatchMode=yes", "StrictHostKeyChecking=yes", "UpdateHostKeys=no",
                "IdentitiesOnly=yes", "PreferredAuthentications=publickey", "ForwardAgent=no",
                "ClearAllForwardings=yes", "ControlMaster=no", "ControlPath=none",
                "ConnectionAttempts=1", "ConnectTimeout=9"):
        argv += ["-o", opt]
    try:
        result = subprocess.run(argv + [host, "/bin/bash -s"], input=command.encode(),
                                capture_output=True, timeout=100 if prompt else 25)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TrialError("SSH unavailable or timed out. Check status before retrying.") from exc
    if result.returncode:
        if result.returncode == 42:
            raise TrialError("Kernel or trial changed before write. Read status again.")
        if write and not prompt and b"password is required" in result.stderr:
            raise TrialError("Administrator approval required. Use --prompt on a logged-in tablet.")
        raise TrialError(f"SSH or remote command failed ({result.returncode}). Check status before retrying.")
    return result.stdout.decode("utf8", "replace")


def snapshot(host, expected):
    for _ in range(4):
        sample = decode(ssh(host, READ))
        if sample is not None:
            if expected and sample["kernel_uuid"] != expected:
                raise TrialError("Kernel UUID mismatch.")
            return sample
        time.sleep(0.15)
    raise TrialError("Snapshot changed during collection.")


def write_command(before, plan, prompt):
    uuid = str(UUID(before["kernel_uuid"])).upper()
    seq = int(fields(before["evidence"])["seq"])
    current = int(before["trial"])
    # Run these checks after any GUI approval too, before the single selector write.
    guard = (f'test "$({SYSCTL} -n kern.uuid)" = {uuid} || exit 42\n'
             f'test "$({SYSCTL} -n {BASE}trial)" = {current} || exit 42\n'
             f'case "$({SYSCTL} -n {BASE}evidence)" in "seq={seq} "*) ;; *) exit 42 ;; esac\n')
    change = f"{SYSCTL} -w {BASE}trial={int(plan)}"
    if prompt:
        script = "do shell script " + json.dumps(guard + change) + " with administrator privileges"
        return "/usr/bin/osascript -e " + shlex.quote(script) + "\n"
    return guard + "/usr/bin/sudo -n " + change + "\n"


def completed(sample, plan, old_seq):
    e = fields(sample["evidence"])
    s = fields(sample["status"])
    if s.get("pending") != "0":
        return False
    if plan >= ON_CONNECT:
        if int(sample["trial"]) == plan:
            return True  # An armed selector has no new hardware receipt.
        plan -= ON_CONNECT  # The cable was already inserted during the readback.
    if int(sample["trial"]) != plan:
        raise TrialError("Trial superseded or cable changed.")
    if plan == 0 and s.get("hpd") == "0" and e.get("held") == "0":
        return True  # Only the selector was reset while disconnected.
    if plan not in (0, 90) and s.get("hpd") != "1":
        raise TrialError("HPD lost during trial.")
    return e["seq"] != old_seq and e.get("plan") == str(plan) and e.get("done") == "1"


def outcome(sample, plan):
    if plan is None:
        return "status"
    s, e = fields(sample["status"]), fields(sample["evidence"])
    if plan >= ON_CONNECT:
        if int(sample["trial"]) == plan:
            return "armed-restore-pending" if e.get("held") == "1" else "armed"
        plan -= ON_CONNECT
    if plan == 0 and s.get("hpd") == "0" and e.get("held") == "0":
        return "auto-disconnected"
    level = plan // 10 % 10
    if e.get("held") == "1" and (e.get("stopped") == "1" or e.get("bus") == "restore_pending"):
        return "restore-pending"
    if e.get("err") != "0":
        return "failed"
    if level in (1, 2, 3, 9):
        wanted = {1: "survey", 2: "identified", 3: "routed", 9: "released"}[level]
        ok = e.get("bus") == wanted and e.get("held") == "0" and e.get("stopped") == "1"
    elif level in (4, 5, 6):
        ok = (e.get("stage") == str(level - 2) and e.get("held") == "0"
              and e.get("stopped") == "1")
        if level == 4:
            ok = ok and e.get("caps", "")[:2] not in ("", "00", "ff")
        if level == 5:
            ok = ok and e.get("edid") == "1"
    else:
        ok = e.get("stopped") == "0" and s.get("hpd") == "1"
        if level == 0:
            ok = ok and e.get("stage") in ("4", "5")
        elif level == 7:
            ok = ok and e.get("stage") == "5" and e.get("bist") == s.get("bist") == "1"
        else:
            ok = ok and e.get("stage") == "5" and e.get("scanout") == s.get("active") == "1"
    return "stage-reached" if ok else "incomplete"


def run(args, plan, report):
    expected = None
    if args.receipt:
        expected = str(UUID(json.loads(args.receipt.read_text(encoding="utf-8-sig"))["kernel_uuid"])).upper()
    before = snapshot(args.host, expected)
    report["before"] = before
    initial = fields(before["evidence"])
    if plan is not None:
        if initial.get("trial_api") != "2":
            raise TrialError("Installed kernel lacks trial_api=2. Status only.")
        status = fields(before["status"])
        if plan >= ON_CONNECT and status.get("hpd") != "0":
            raise TrialError("Disconnect the adapter before using --on-connect.")
        if (status.get("pending") != "0"
                or (initial.get("done") == "0" and initial["seq"] != "0")):
            raise TrialError("An earlier trial is still running.")
        report["write_attempted"] = True
        ssh(args.host, write_command(before, plan, args.prompt), write=True, prompt=args.prompt)
        deadline = time.monotonic() + 20
        while True:
            latest = snapshot(args.host, before["kernel_uuid"])
            report["after"] = latest
            if completed(latest, plan, initial["seq"]):
                break
            if time.monotonic() >= deadline:
                raise TrialError("No fresh completed receipt. No automatic rewrite.")
            time.sleep(0.25)
    else:
        latest = before
    result = outcome(latest, plan)
    status = fields(latest["status"])
    if status.get("active") == "1":
        time.sleep(0.8)
        check = snapshot(args.host, before["kernel_uuid"])
        report["follow_up"] = check
        now = fields(check["status"])
        if (latest["trial"] != check["trial"] or latest["evidence"] != check["evidence"]
                or now.get("active") != "1" or now.get("pending") != "0"):
            raise TrialError("Output changed during frame sampling.")
        report["frame_delta"] = (int(now["frames"]) - int(status["frames"])) & 0xffffffff
        if plan is not None and not report["frame_delta"]:
            result = "frames-stalled"
    report["result"] = result


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        plan = encode(args)
    except TrialError as exc:
        p.error(str(exc))
    record = dict(action=args.action, plan=plan, write_attempted=False)
    if args.dry_run:
        print(json.dumps(record))
        return 0
    path = args.out or (Path.home() / ".tb710fu/dp-trials") / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ-") + args.action + ".json")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf8") as out:
            try:
                run(args, plan, record)
            except TrialError as exc:
                record.update(result="error", error=str(exc))
            except (OSError, KeyError, TypeError, ValueError, AttributeError):
                record.update(result="error", error="Invalid receipt, local file or response.")
            json.dump(record, out, indent=2)
    except OSError:
        print("Cannot create or save output file. Use a new writable path.", file=sys.stderr)
        return 2
    print("result", record["result"], "plan", plan, "record", path)
    if "error" in record:
        print(record["error"], file=sys.stderr)
    sample = record.get("follow_up") or record.get("after") or record.get("before")
    if sample:
        print("kernel", sample["kernel_uuid"], "selector", sample["trial"], "screens", sample["screens"])
        if int(sample["trial"]) >= ON_CONNECT:
            print("armed for next connection", int(sample["trial"]) - ON_CONNECT,
                  "- the receipt below belongs to the previous attempt")
        print(sample["status"])
        print(sample["evidence"])
        print(sample["wcd_status"])
        print(sample["bus"])
        if "frame_delta" in record:
            print("frame_delta", record["frame_delta"])
    return 0 if record["result"] in ("status", "stage-reached", "auto-disconnected", "armed") else 1


if __name__ == "__main__":
    sys.exit(main())

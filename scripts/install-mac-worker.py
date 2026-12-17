"""Install the Mac worker for the current user, preserving the previous release."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server.local_worker import configuration

parser = argparse.ArgumentParser()
parser.add_argument("--config", required=True)
args = parser.parse_args()
config = Path(args.config).resolve()
configuration(config)
bundle = config.parent
release = bundle / ("release-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
release.mkdir(mode=0o700)
shutil.copytree(Path(__file__).resolve().parent.parent / "server", release / "server",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
logs = bundle / "logs"
logs.mkdir(mode=0o700, exist_ok=True)
label = "org.shengxu.local-worker"
plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
plist.parent.mkdir(exist_ok=True)
old = plist.read_bytes() if plist.exists() else None
program = {"Label":label, "ProgramArguments":[sys.executable, "-m", "server.local_worker", "--config", str(config)],
           "WorkingDirectory":str(release), "RunAtLoad":True, "KeepAlive":True, "ThrottleInterval":30,
           "ExitTimeOut":45, "ProcessType":"Background",
           "EnvironmentVariables":{"PATH":"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
           "StandardOutPath":str(logs/"worker.log"), "StandardErrorPath":str(logs/"worker-error.log")}
target = "gui/" + str(os.getuid())
subprocess.run(["launchctl", "bootout", target + "/" + label], capture_output=True)
plist.write_bytes(plistlib.dumps(program))
for attempt in range(40):
    started = subprocess.run(["launchctl", "bootstrap", target, str(plist)], capture_output=True)
    if started.returncode == 0:
        break
    # bootout can return before launchd releases the old service label.
    time.sleep(.25)
else:
    if old:
        plist.write_bytes(old)
        subprocess.run(["launchctl", "bootstrap", target, str(plist)], capture_output=True)
    raise SystemExit("工作站未能啟動，已保留原有設定。") from None
print("聲緒地端工作站已安裝，登入 Mac 後會自動連線。")
